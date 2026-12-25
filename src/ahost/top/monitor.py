from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ..config import Config
from ..gpu import LiveGpu, live
from ..jobs import service
from ..jobs.gpus import Holder, holders
from ..jobs.nomad import GpuStats, HostStats, Node, NomadError
from ..manifest_io import load_all
from .local import LocalReader

HISTORY = 1200
LOCAL = "local"


@dataclass
class GpuView:
    label: str
    name: str
    util: float | None
    used_mib: float | None
    total_mib: float | None
    temp: float | None
    power: float | None
    power_limit: float | None
    healthy: bool
    fresh: bool
    holder: Holder | None
    history: list[float | None]


@dataclass
class MachineView:
    name: str
    state: Literal["online", "offline", "stale"]
    note: str = ""
    stats: HostStats | None = None
    cpu_history: list[float | None] = field(default_factory=list)
    down_history: list[float | None] = field(default_factory=list)
    up_history: list[float | None] = field(default_factory=list)
    gpus: list[GpuView] = field(default_factory=list)


@dataclass
class RunView:
    run: service.Run
    gpus: list[str]


@dataclass
class Frame:
    now: float
    interval: float
    ticks: int
    machines: list[MachineView]
    jobs: Literal["off", "ok", "stale"]
    runs: list[RunView]
    queue_note: str = ""
    warnings: list[str] = field(default_factory=list)


def explain(e: Exception) -> str:
    if isinstance(e, NomadError):
        if e.status == 0 and e.message.startswith("nomad unreachable"):
            return "Nomad is not reachable"
        if e.status == 403:
            return "Nomad refused the token"
        if "No path to node" in e.message or "Unknown node" in e.message:
            return "Nomad has no connection to it"
    return " ".join(str(e).split())[:200] or type(e).__name__


class Source[T]:
    def __init__(self, read: Callable[[], T], max_age: float) -> None:
        self._read = read
        self._max_age = max_age
        self._thread: threading.Thread | None = None
        self.value: T | None = None
        self.error: str | None = None
        self.at: float | None = None
        self._mono = time.monotonic()

    def poll(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def wait(self) -> None:
        if self._thread:
            self._thread.join()

    def _run(self) -> None:
        try:
            value = self._read()
        except Exception as e:
            self.error = explain(e)
            return
        self.value, self.at, self._mono, self.error = value, time.time(), time.monotonic(), None

    @property
    def fresh(self) -> bool:
        return self.at is not None and self.error is None and self._age() <= self._max_age

    def _age(self) -> float:
        return time.monotonic() - self._mono

    def note(self) -> str:
        if self.fresh:
            return ""
        if self.at is None and self.error is None and self._age() <= self._max_age:
            return "waiting for the first reading"
        return f"{self.error or 'no answer'}, {last_reading(self.at)}"


def last_reading(at: float | None) -> str:
    if at is None:
        return "no reading yet"
    then = time.localtime(at)
    today = then[:3] == time.localtime()[:3]
    return "last reading " + time.strftime("%H:%M:%S" if today else "%d %b %H:%M", then)


def read_cluster(cfg: Config) -> tuple[list[Node], list[service.Run]]:
    c = service.client(cfg)
    return c.nodes(), service.queue(cfg, c)


def read_apps(cfg: Config) -> tuple[dict[str, str], list[str]]:
    apps, broken = load_all(Path(cfg.paths.apps_dir))
    return service.app_cards(cfg, apps), sorted(broken)


def current_nodes(nodes: list[Node]) -> list[Node]:
    online = {n.name for n in nodes if n.online}
    return sorted((n for n in nodes if n.online or n.name not in online), key=lambda n: (n.name, n.id))


def short(name: str) -> str:
    return name.removeprefix("NVIDIA ").removeprefix("GeForce ")


class Monitor:
    def __init__(self, cfg: Config, interval: float) -> None:
        self.cfg = cfg
        self.interval = interval
        self.max_age = max(5.0, 3 * interval)
        self.ticks = 0
        self.local = Source(LocalReader(), self.max_age)
        self.gpus: Source[list[LiveGpu]] = Source(live if cfg.gpu.enabled else list, self.max_age)
        self.apps = Source(lambda: read_apps(cfg), self.max_age)
        self.cluster = Source(lambda: read_cluster(cfg), self.max_age)
        self.remote: dict[str, Source[HostStats]] = {}
        self._history: dict[str, deque[float | None]] = {}

    def _nodes(self) -> list[Node]:
        return current_nodes(self.cluster.value[0]) if self.cluster.value else []

    def _is_local(self, node: Node) -> bool:
        return node.name == service.ahost_node(self.cfg)

    def _remote_reader(self, node_id: str) -> Callable[[], HostStats]:
        return lambda: service.client(self.cfg).host_stats(node_id)

    def poll(self, wait: bool = False) -> None:
        first = [self.local, self.gpus, self.apps]
        if self.cfg.jobs.enabled:
            first.append(self.cluster)
        for s in first:
            s.poll()
        if wait:
            for s in first:
                s.wait()
        nodes = [n for n in self._nodes() if not self._is_local(n)]
        self.remote = {
            n.id: self.remote.get(n.id) or Source(self._remote_reader(n.id), self.max_age) for n in nodes
        }
        online = [self.remote[n.id] for n in nodes if n.online]
        for s in online:
            s.poll()
        if wait:
            for s in online:
                s.wait()

    def tick(self) -> Frame:
        self.ticks += 1
        return self._frame(record=True)

    def frame(self) -> Frame:
        return self._frame(record=False)

    def _track(self, key: str, value: float | None, seen: set[str], record: bool) -> list[float | None]:
        seen.add(key)
        h = self._history.setdefault(key, deque(maxlen=HISTORY))
        if record:
            h.append(value)
        return list(h)

    def _frame(self, record: bool) -> Frame:
        nodes, runs = self.cluster.value or ([], [])
        nodes = current_nodes(nodes)
        cards, broken = self.apps.value or ({}, [])
        held: dict[str, Holder] = {u: Holder(kind="app", name=name) for u, name in cards.items()}
        held |= holders(nodes, cards, runs)
        seen: set[str] = set()
        labels: dict[str, str] = {}

        def view(node: Node | None) -> MachineView:
            here = node is None or self._is_local(node)
            source = self.local if here else self.remote.get(node.id)
            stats = source.value if source else None
            fresh = bool(source and source.fresh)
            state: Literal["online", "offline", "stale"] = "online" if fresh else "stale"
            note = source.note() if source else "waiting for the first reading"
            if here:
                if node and self.cluster.fresh and not (node.online and node.eligible):
                    note = note or "takes no jobs"
            elif not self.cluster.fresh:
                fresh, state = False, "stale"
                note = (
                    f"{self.cluster.error or 'Nomad does not answer'}, {last_reading(source and source.at)}"
                )
            elif not node.online:
                fresh, state = False, "offline"
                note = last_reading(source and source.at)
            elif fresh and not node.eligible:
                note = "takes no jobs"
            key = LOCAL if here else node.id
            gpus = self._gpus(node, here, stats, fresh, held, labels, seen, record)
            now = stats if fresh else None

            def track(name: str, value: float | None) -> list[float | None]:
                return self._track(f"{key} {name}", value, seen, record)

            return MachineView(
                name=node.name if node else service.ahost_node(self.cfg),
                state=state,
                note=note,
                stats=stats,
                cpu_history=track("cpu", now and now.cpu_percent),
                down_history=track("down", now and now.net_down),
                up_history=track("up", now and now.net_up),
                gpus=gpus,
            )

        machines = [view(n) for n in nodes]
        if not any(self._is_local(n) for n in nodes):
            machines.insert(0, view(None))
        self._history = {k: v for k, v in self._history.items() if k in seen}

        warnings = []
        if note := self.gpus.note():
            warnings.append(f"GPUs of this machine: {note}")
        if note := self.apps.note():
            warnings.append(f"app manifests: {note}")
        if broken:
            warnings.append(f"broken app manifests, their GPUs may look free: {', '.join(broken)}")
        jobs: Literal["off", "ok", "stale"] = "off"
        if self.cfg.jobs.enabled:
            jobs = "ok" if self.cluster.fresh else "stale"
        return Frame(
            now=time.time(),
            interval=self.interval,
            ticks=self.ticks,
            machines=machines,
            jobs=jobs,
            runs=[RunView(r, [labels.get(u, "?") for u in r.gpus]) for r in runs],
            queue_note=self.cluster.note(),
            warnings=warnings,
        )

    def _gpus(
        self,
        node: Node | None,
        here: bool,
        stats: HostStats | None,
        fresh: bool,
        held: dict[str, Holder],
        labels: dict[str, str],
        seen: set[str],
        record: bool,
    ) -> list[GpuView]:
        listed = {g.uuid: g for g in node.gpus} if node else {}
        read: dict[str, LiveGpu | GpuStats]
        if here:
            fresh = self.gpus.fresh
            read = {g.uuid: g for g in self.gpus.value or []}
            order = [*read, *sorted(set(listed) - set(read))]
        else:
            read = {g.uuid: g for g in (stats.gpus if stats else [])}
            order = sorted(set(listed) | set(read), key=lambda u: ((listed.get(u) or read[u]).name, u))
        views = []
        for i, uuid in enumerate(order):
            g = read.get(uuid)
            labels[uuid] = str(g.index if isinstance(g, LiveGpu) else i)
            util = g.util if g else None
            views.append(
                GpuView(
                    label=labels[uuid],
                    name=short((g or listed[uuid]).name),
                    util=util,
                    used_mib=g.used_mib if g else None,
                    total_mib=g.total_mib if g else None,
                    temp=g.temp if g else None,
                    power=g.power if g else None,
                    power_limit=g.power_limit if g else None,
                    healthy=listed[uuid].healthy if uuid in listed else True,
                    fresh=fresh,
                    holder=held.get(uuid),
                    history=self._track(uuid, util if fresh else None, seen, record),
                )
            )
        return views
