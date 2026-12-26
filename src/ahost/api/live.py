from __future__ import annotations

import logging
import threading
import time
from collections import Counter, deque
from collections.abc import Callable
from concurrent.futures import Future, wait
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel

from ..config import Config
from ..jobs import service
from ..jobs.gpus import Holder, holders
from ..jobs.nomad import Disk, HostStats, Node
from ..top.monitor import Frame, GpuView, MachineView, Monitor, Source, read_apps, read_cluster
from . import system

INTERVAL = 1.0
IDLE_PAUSE = 9.0
IDLE_SETTLE = 2.0
REST_AFTER = 600.0
REST_PAUSE = 58.0
WATCHED_FOR = 15.0
WINDOW = 300
MARGIN = 75
SAMPLES = WINDOW + MARGIN
RECENT_RUNS = 10
ACTIVE_RUNS = 50
APPS_EVERY = 5.0
CLUSTER_EVERY = 2.0
CPU_SPAN = 0.4
CPU_WAIT = 1.5
LOCAL_LIMIT = 3.0

log = logging.getLogger(__name__)
_cpu_turn = threading.Lock()


def take_cpu_turn[T](read: Callable[..., T], *args: object) -> T:
    mine = _cpu_turn.acquire(timeout=CPU_WAIT)
    try:
        last = float(str(system._prev["t"]))
        time.sleep(max(0.0, CPU_SPAN - (time.monotonic() - last)))
        return read(*args)
    finally:
        if mine:
            _cpu_turn.release()


class Limited[T]:
    def __init__(self, read: Callable[[], T]) -> None:
        self._read = read
        self._running: Future[T] | None = None

    def __call__(self) -> T:
        if self._running is None:
            self._running = Future()
            threading.Thread(target=self._run, args=(self._running,), daemon=True).start()
            wait([self._running], LOCAL_LIMIT)
        if not self._running.done():
            raise TimeoutError("a local disk does not answer")
        done, self._running = self._running, None
        return done.result()

    def _run(self, future: Future[T]) -> None:
        try:
            future.set_result(self._read())
        except Exception as e:
            future.set_exception(e)


class PacedSource[T](Source[T]):
    def __init__(self, read: Callable[[], T], every: float) -> None:
        super().__init__(read, 3 * every + 2)
        self._every = every
        self._polled: float | None = None

    def poll(self) -> None:
        now = time.monotonic()
        if self._polled is None or now - self._polled >= self._every:
            self._polled = now
            super().poll()


@dataclass
class HeldGpu(GpuView):
    holder: Holder | None = None


class LiveMonitor(Monitor):
    def __init__(self, cfg: Config) -> None:
        super().__init__(cfg, INTERVAL)
        read_local = Limited(self.local._read)
        self.local = Source(lambda: take_cpu_turn(read_local), self.max_age)
        self.apps = PacedSource(lambda: read_apps(cfg), APPS_EVERY)
        self.cluster = PacedSource(lambda: read_cluster(cfg), CLUSTER_EVERY)
        self._holders: dict[str, Holder] = {}

    def nodes(self) -> list[Node]:
        return self._nodes()

    def _frame(self, record: bool) -> Frame:
        cards, _ = self.apps.value or ({}, [])
        nodes, runs = self.cluster.value or ([], [])
        pinned: dict[str, Holder] = {uuid: {"kind": "app", "name": name} for uuid, name in cards.items()}
        self._holders = pinned | holders(nodes, cards, runs)
        return super()._frame(record)

    def _gpus(
        self,
        node: Node | None,
        here: bool,
        stats: HostStats | None,
        fresh: bool,
        held: set[str],
        labels: dict[str, str],
        seen: set[str],
        record: bool,
    ) -> list[GpuView]:
        own: dict[str, str] = {}
        views = super()._gpus(node, here, stats, fresh, held, own, seen, record)
        labels.update(own)
        return [
            HeldGpu(**vars(view), holder=self._holders.get(uuid))
            for uuid, view in zip(own, views, strict=True)
        ]


class Readings(Protocol):
    cfg: Config

    def poll(self) -> None: ...
    def tick(self) -> Frame: ...
    def nodes(self) -> list[Node]: ...


class LiveGpuState(BaseModel):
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
    in_use: bool
    holder: Holder | None


class LiveMachine(BaseModel):
    key: str
    name: str
    state: Literal["online", "offline", "stale"]
    note: str
    ahost: bool
    takes_jobs: bool
    address: str | None
    uptime: int | None
    cores: list[float]
    load: tuple[float, float, float] | None
    mem_total: int | None
    mem_available: int | None
    mem_cached: int | None
    swap_total: int | None
    swap_used: int | None
    disks: list[Disk]
    disk_read: float | None
    disk_write: float | None
    net_down: float | None
    net_up: float | None
    gpus: list[LiveGpuState]


class LiveRun(BaseModel):
    id: str
    job: str
    state: service.State
    priority: int
    machine: str | None
    gpus: list[str]
    submitted: str
    started: str | None
    finished: str | None
    exit_code: int | None


class LiveHistory(BaseModel):
    at: list[float]
    machines: dict[str, dict[str, list[float | None]]]


class LiveView(BaseModel):
    now: float
    window: int
    machines: list[LiveMachine]
    jobs: Literal["off", "ok", "stale"]
    queue_note: str
    warnings: list[str]
    counts: dict[service.State, int]
    runs: list[LiveRun]
    history: LiveHistory


@dataclass(frozen=True)
class Sample:
    at: float
    machines: dict[str, dict[str, float | None]]


def _keyed(machines: list[MachineView]) -> list[tuple[str, MachineView]]:
    seen: Counter[str] = Counter()
    keyed = []
    for m in machines:
        seen[m.name] += 1
        keyed.append((m.name if seen[m.name] == 1 else f"{m.name} {seen[m.name]}", m))
    return keyed


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def _series(m: MachineView) -> dict[str, float | None]:
    s = m.stats if m.state == "online" else None
    values: dict[str, float | None] = {
        "cpu": s and s.cpu_percent,
        "mem": s and s.mem_total - s.mem_available,
        "down": s and s.net_down,
        "up": s and s.net_up,
    }
    for g in m.gpus:
        now = g if g.fresh else None
        values[f"gpu{g.label}.util"] = now and now.util
        values[f"gpu{g.label}.mem"] = now and now.used_mib
        values[f"gpu{g.label}.temp"] = now and now.temp
        values[f"gpu{g.label}.power"] = now and now.power
    return {k: _rounded(v) for k, v in values.items()}


def _machine(key: str, m: MachineView, node: Node | None, cfg: Config) -> LiveMachine:
    s = m.stats
    return LiveMachine(
        key=key,
        name=m.name,
        state=m.state,
        note=m.note,
        ahost=m.name == service.ahost_node(cfg),
        takes_jobs=bool(node and node.online and node.eligible),
        address=node.address if node else None,
        uptime=s.uptime if s else None,
        cores=[round(c, 1) for c in s.cores] if s else [],
        load=s.load if s else None,
        mem_total=s.mem_total if s else None,
        mem_available=s.mem_available if s else None,
        mem_cached=s.mem_cached if s else None,
        swap_total=s.swap_total if s else None,
        swap_used=s.swap_used if s else None,
        disks=s.disks if s else [],
        disk_read=_rounded(s.disk_read) if s else None,
        disk_write=_rounded(s.disk_write) if s else None,
        net_down=_rounded(s.net_down) if s else None,
        net_up=_rounded(s.net_up) if s else None,
        gpus=[LiveGpuState(**{"holder": None, **vars(g)}) for g in m.gpus],
    )


def _runs(frame: Frame) -> list[LiveRun]:
    def of(*states: service.State) -> list[LiveRun]:
        return [
            LiveRun(**{**v.run.model_dump(), "gpus": v.gpus}) for v in frame.runs if v.run.state in states
        ]

    waiting = sorted(of("waiting"), key=lambda r: (-r.priority, r.submitted))
    finished = sorted(of(*service.FINISHED), key=lambda r: r.finished or r.submitted, reverse=True)
    return [*(of("running") + waiting)[:ACTIVE_RUNS], *finished[:RECENT_RUNS]]


def _history(samples: list[Sample]) -> LiveHistory:
    names: dict[str, dict[str, None]] = {}
    for s in samples:
        for machine, values in s.machines.items():
            names.setdefault(machine, {}).update(dict.fromkeys(values))
    return LiveHistory(
        at=[s.at for s in samples],
        machines={
            machine: {n: [s.machines.get(machine, {}).get(n) for s in samples] for n in series}
            for machine, series in names.items()
        },
    )


class Feed:
    def __init__(self, monitor: Readings) -> None:
        self.monitor = monitor
        self._samples: deque[Sample] = deque(maxlen=SAMPLES)
        self._frame: Frame | None = None
        self._lock = threading.Lock()
        self._watched = 0.0
        self._seen = time.monotonic()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True, name="ahost-live")
                self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    @property
    def watched(self) -> bool:
        return time.monotonic() < self._watched

    def _pause(self) -> float:
        return REST_PAUSE if time.monotonic() - self._seen > REST_AFTER else IDLE_PAUSE

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.monitor.poll()
                self._stop.wait(INTERVAL if self.watched else IDLE_SETTLE)
                self.sample()
            except Exception:
                log.exception("live readings failed, trying again")
                self._stop.wait(INTERVAL)
            if not self.watched:
                self._wake.wait(self._pause())
            self._wake.clear()

    def sample(self) -> None:
        frame = self.monitor.tick()
        machines = {key: _series(m) for key, m in _keyed(frame.machines)}
        with self._lock:
            self._frame = frame
            self._samples.append(Sample(round(frame.now, 3), machines))

    def watch(self) -> None:
        self._seen = time.monotonic()
        self._watched = self._seen + WATCHED_FOR
        self._wake.set()
        self.start()

    def view(self, since: float = 0.0) -> LiveView:
        with self._lock:
            frame, samples = self._frame, list(self._samples)
        now = time.time()
        shown = [s for s in samples if s.at > max(since, now - WINDOW - MARGIN)]
        nodes = {n.name: n for n in self.monitor.nodes()}
        machines = _keyed(frame.machines) if frame else []
        return LiveView(
            now=now,
            window=WINDOW,
            machines=[_machine(k, m, nodes.get(m.name), self.monitor.cfg) for k, m in machines],
            jobs=frame.jobs if frame else "off",
            queue_note=frame.queue_note if frame else "",
            warnings=frame.warnings if frame else [],
            counts=Counter(v.run.state for v in frame.runs) if frame else {},
            runs=_runs(frame) if frame else [],
            history=_history(shown),
        )
