from __future__ import annotations

import contextlib
import gzip
import json
import math
import os
import re
import stat
import threading
import time
import zlib
from array import array
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import IO, Literal

from pydantic import BaseModel

DAY = 86400.0
WINDOWS = {"24h": DAY, "7d": 7 * DAY, "30d": 30 * DAY, "all": math.inf}
SILENT_AFTER = DAY
MAX_LINE = 4096
HEAD = 256
LINES_PER_CHECK = 500
REPORT_TTL = 10.0
SIZES = {"<10MB", "10-100MB", "100MB-1GB", ">1GB"}

_AT = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z", re.ASCII)
_REF = re.compile(r"[0-9a-f]{16}")
_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
_MACHINE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
_CARD = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()/+-]{0,63}")


def _text(pattern: re.Pattern[str]) -> Callable[[object], bool]:
    return lambda v: type(v) is str and pattern.fullmatch(v) is not None


def _flag(v: object) -> bool:
    return type(v) is bool


_BASE = {"v": lambda v: type(v) is int and v == 1, "event": _text(_SLUG), "at": _text(_AT)}
_PLACE = {"machine": _text(_MACHINE), "card": _text(_CARD)}
_RUN = _BASE | {"ref": _text(_REF), "job_type": _text(_SLUG)}
FIELDS: dict[str, dict[str, Callable[[object], bool]]] = {
    "queued": _RUN | {"size": lambda v: type(v) is str and v in SIZES},
    "started": _RUN | _PLACE,
    "finished": _RUN | _PLACE | {"ok": _flag, "code": _text(_SLUG)},
    "local": _BASE | {"job_type": _text(_SLUG), "ok": _flag},
}


class Spread(BaseModel):
    count: int
    median: float | None
    p95: float | None


class TypeRow(BaseModel):
    job_type: str
    queued: int
    failed: int
    wait: Spread
    run: Spread


class BrowserRow(BaseModel):
    job_type: str
    ok: int
    failed: int


class FailureRow(BaseModel):
    code: str
    count: int


class PlaceRow(BaseModel):
    machine: str
    card: str
    runs: int
    failed: int
    busy_seconds: float


class Window(BaseModel):
    queued: int
    finished: int
    failed: int
    browser: int
    wait: Spread
    run: Spread
    types: list[TypeRow]
    browser_types: list[BrowserRow]
    failures: list[FailureRow]
    places: list[PlaceRow]


class Report(BaseModel):
    waiting: int
    running: int
    silent: int
    events: int
    skipped: int
    windows: dict[str, Window]


class Metrics(BaseModel):
    state: Literal["off", "missing", "error", "reading", "ready"]
    detail: str = ""
    progress: float = 0.0
    report: Report | None = None


def parse(line: bytes) -> dict | None:
    try:
        event = json.loads(line)
        fields = FIELDS[event["event"]]
        if event.keys() != fields.keys() or not all(ok(event[k]) for k, ok in fields.items()):
            return None
        at = datetime.fromisoformat(event["at"]).timestamp()
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        return None
    return event | {"at": at} if at > 0 else None


class _Names:
    def __init__(self) -> None:
        self.ids: dict = {}
        self.names: list = []

    def id(self, name: object) -> int:
        i = self.ids.get(name)
        if i is None:
            i = self.ids[name] = len(self.names)
            self.names.append(name)
        return i


class Events:
    def __init__(self) -> None:
        self.count = 0
        self.skipped = 0
        self._row: dict[int, int] = {}
        self._types, self._codes, self._places = _Names(), _Names(), _Names()
        self._queued, self._started, self._finished = array("d"), array("d"), array("d")
        self._type, self._code, self._place = array("I"), array("I"), array("I")
        self._ok = array("b")
        self._local: dict[tuple[str, bool], array] = defaultdict(lambda: array("d"))

    def add(self, line: bytes) -> None:
        e = parse(line)
        if e is None:
            self.skipped += 1
            return
        self.count += 1
        kind, at = e["event"], e["at"]
        if kind == "local":
            self._local[e["job_type"], e["ok"]].append(at)
            return
        i = self._row_of(int(e["ref"], 16), e["job_type"])
        if kind == "queued":
            self._queued[i] = min(at, self._queued[i] or at)
        elif kind == "started":
            self._started[i] = min(at, self._started[i] or at)
        elif at >= self._finished[i]:
            self._finished[i] = at
            self._ok[i] = e["ok"]
            self._code[i] = self._codes.id(e["code"])
            self._place[i] = self._places.id((e["machine"], e["card"]))

    def _row_of(self, ref: int, job_type: str) -> int:
        i = self._row.get(ref)
        if i is None:
            i = self._row[ref] = len(self._ok)
            for times in (self._queued, self._started, self._finished):
                times.append(0.0)
            self._type.append(self._types.id(job_type))
            self._code.append(0)
            self._place.append(0)
            self._ok.append(0)
        return i

    def report(self, now: float) -> Report:
        spans = list(WINDOWS.values())
        parts = [_Tally() for _ in spans]

        def part(at: float) -> _Tally:
            age = now - at
            return parts[next(i for i, span in enumerate(spans) if age <= span)]

        waiting = running = silent = 0
        rows = zip(
            self._queued,
            self._started,
            self._finished,
            self._type,
            self._code,
            self._place,
            self._ok,
            strict=True,
        )
        for queued, started, finished, kind, code, place, ok in rows:
            if queued:
                part(queued).queued[kind] += 1
            if queued and started:
                part(started).wait[kind].append(max(0.0, started - queued))
            if finished:
                p = part(finished)
                took = max(0.0, finished - started) if started else None
                p.finished(kind, code, place, bool(ok), took)
            elif now - (started or queued) > SILENT_AFTER:
                silent += 1
            elif started:
                running += 1
            else:
                waiting += 1
        for (job_type, ok), times in self._local.items():
            for at in times:
                part(at).local[job_type, ok] += 1
        total, windows = _Tally(), {}
        for name, p in zip(WINDOWS, parts, strict=True):
            total.merge(p)
            windows[name] = total.window(self._types.names, self._codes.names, self._places.names)
        return Report(
            waiting=waiting,
            running=running,
            silent=silent,
            events=self.count,
            skipped=self.skipped,
            windows=windows,
        )


def _spread(values: list[float]) -> Spread:
    v = sorted(values)

    def rank(p: float) -> float | None:
        return round(v[math.ceil(p * len(v)) - 1], 3) if v else None

    return Spread(count=len(v), median=rank(0.5), p95=rank(0.95))


class _Tally:
    def __init__(self) -> None:
        self.queued: Counter = Counter()
        self.failed: Counter = Counter()
        self.codes: Counter = Counter()
        self.local: Counter = Counter()
        self.place_runs: Counter = Counter()
        self.place_failed: Counter = Counter()
        self.place_busy: Counter = Counter()
        self.wait: dict[int, list[float]] = defaultdict(list)
        self.run: dict[int, list[float]] = defaultdict(list)

    def finished(self, kind: int, code: int, place: int, ok: bool, took: float | None) -> None:
        self.place_runs[place] += 1
        if took is not None:
            self.run[kind].append(took)
            self.place_busy[place] += took
        if not ok:
            self.failed[kind] += 1
            self.codes[code] += 1
            self.place_failed[place] += 1

    def merge(self, other: _Tally) -> None:
        for name, theirs in vars(other).items():
            mine = getattr(self, name)
            if isinstance(mine, Counter):
                mine.update(theirs)
            else:
                for kind, values in theirs.items():
                    mine[kind].extend(values)

    def window(self, types: list[str], codes: list[str], places: list[tuple[str, str]]) -> Window:
        kinds = {*self.queued, *self.wait, *self.run, *self.failed}
        rows = [
            TypeRow(
                job_type=types[k],
                queued=self.queued[k],
                failed=self.failed[k],
                wait=_spread(self.wait.get(k, [])),
                run=_spread(self.run.get(k, [])),
            )
            for k in kinds
        ]
        browser = [
            BrowserRow(job_type=t, ok=self.local[t, True], failed=self.local[t, False])
            for t in {t for t, _ in self.local}
        ]
        used = [
            PlaceRow(
                machine=places[p][0],
                card=places[p][1],
                runs=n,
                failed=self.place_failed[p],
                busy_seconds=round(self.place_busy[p], 3),
            )
            for p, n in self.place_runs.items()
        ]
        failures = [FailureRow(code=codes[c], count=n) for c, n in self.codes.items()]
        return Window(
            queued=self.queued.total(),
            finished=self.place_runs.total(),
            failed=self.codes.total(),
            browser=self.local.total(),
            wait=_spread([x for v in self.wait.values() for x in v]),
            run=_spread([x for v in self.run.values() for x in v]),
            types=sorted(rows, key=lambda r: (-r.queued, r.job_type)),
            browser_types=sorted(browser, key=lambda r: (-r.ok - r.failed, r.job_type)),
            failures=sorted(failures, key=lambda r: (-r.count, r.code)),
            places=sorted(used, key=lambda r: (-r.busy_seconds, r.machine, r.card)),
        )


class Reader:
    def __init__(self, path: str | None) -> None:
        self._path = Path(path) if path else None
        self._lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self._events = Events()
        self._layout: tuple | None = None
        self._work: Iterator[None] | None = None
        self._offset = 0
        self._head = b""
        self._archived = 0
        self._cached: tuple[float, Report] | None = None

    def read(self, budget: float | None = None) -> Metrics:
        if self._path is None:
            return Metrics(state="off")
        with self._lock:
            try:
                return self._read(budget)
            except (OSError, EOFError, zlib.error) as e:
                self._reset()
                return Metrics(state="error", detail=getattr(e, "strerror", None) or str(e))

    def _read(self, budget: float | None) -> Metrics:
        archives, live = self._files()
        if not archives and live is None:
            self._reset()
            return Metrics(state="missing")
        layout = (tuple((p.name, st.st_ino, st.st_size) for p, st in archives), live and live.st_ino)
        if layout != self._layout or self._rewritten(live):
            self._reset()
            self._layout = layout
        if self._work is None:
            self._work = self._load(archives if self._cached is None else [], live is not None)
        deadline = math.inf if budget is None else time.monotonic() + budget
        for _ in self._work:
            if time.monotonic() >= deadline:
                total = sum(st.st_size for _, st in archives) + (live.st_size if live else 0)
                done = (self._archived + self._offset) / max(1, total)
                return Metrics(state="reading", progress=min(0.99, round(done, 3)))
        self._work = None
        return Metrics(state="ready", progress=1.0, report=self._report())

    def _files(self) -> tuple[list[tuple[Path, os.stat_result]], os.stat_result | None]:
        assert self._path is not None
        rotated = re.compile(re.escape(self._path.name) + r"[.-]\d+(\.gz)?")
        found = {}
        with contextlib.suppress(FileNotFoundError):
            names = [n for n in os.listdir(self._path.parent) if n == self._path.name or rotated.fullmatch(n)]
            for name in sorted(names):
                with contextlib.suppress(FileNotFoundError):
                    st = (self._path.parent / name).stat()
                    if stat.S_ISREG(st.st_mode):
                        found[name] = st
        live = found.pop(self._path.name, None)
        return [
            (self._path.parent / name, st)
            for name, st in found.items()
            if name.removesuffix(".gz") == name or name.removesuffix(".gz") not in found
        ], live

    def _rewritten(self, live: os.stat_result | None) -> bool:
        if live is None or not self._offset:
            return False
        if live.st_size < self._offset:
            return True
        with open(self._path, "rb") as f:
            return f.read(len(self._head)) != self._head

    def _load(self, archives: list[tuple[Path, os.stat_result]], live: bool) -> Iterator[None]:
        for path, st in archives:
            with gzip.open(path) if path.suffix == ".gz" else open(path, "rb") as f:
                yield from self._lines(f, None)
            self._archived += st.st_size
        if live:
            with open(self._path, "rb") as f:
                f.seek(self._offset)
                yield from self._lines(f, self._advance)
                f.seek(0)
                self._head = f.read(min(HEAD, self._offset))

    def _advance(self, size: int) -> None:
        self._offset += size

    def _lines(self, f: IO[bytes], advance: Callable[[int], None] | None) -> Iterator[None]:
        n = 0
        while line := f.readline(MAX_LINE):
            size = len(line)
            if not line.endswith(b"\n"):
                if size < MAX_LINE and advance:
                    return
                while size >= MAX_LINE and (rest := f.readline(MAX_LINE)):
                    size += len(rest)
                    if rest.endswith(b"\n"):
                        break
            self._events.add(line)
            if advance:
                advance(size)
            n += 1
            if n % LINES_PER_CHECK == 0:
                yield

    def _report(self) -> Report:
        now = time.time()
        if self._cached and 0 <= now - self._cached[0] < REPORT_TTL:
            return self._cached[1]
        report = self._events.report(now)
        self._cached = (now, report)
        return report
