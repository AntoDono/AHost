from __future__ import annotations

import gzip
import itertools
import json
import random
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ahost.cli import app
from ahost.config import Config
from ahost.jobs import metrics
from ahost.jobs.metrics import Metrics, Reader, Report, Window

NOW = time.time()
MINUTE, HOUR, DAY = 60, 3600, 86400
PLACE = {"machine": "box", "card": "RTX 3060"}


@pytest.fixture
def path(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(metrics, "REPORT_TTL", 0)
    return tmp_path / "events.jsonl"


def event(kind: str, ago: float, ref: int = 1, job_type: str = "text", **fields) -> dict:
    at = datetime.fromtimestamp(NOW - ago, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    base = {"v": 1, "event": kind, "at": at, "job_type": job_type}
    if kind != "local":
        base["ref"] = f"{ref:016x}"
    extra = {
        "queued": {"size": "<10MB"},
        "started": PLACE,
        "finished": PLACE | {"ok": True, "code": "ok"},
        "local": {"ok": True},
    }
    return base | extra[kind] | fields


def lines(*events: dict) -> str:
    return "".join(json.dumps(e) + "\n" for e in events)


def append(path: Path, text: str) -> None:
    with path.open("a") as f:
        f.write(text)


def report(source: Reader | Path) -> Report:
    m = (Reader(str(source)) if isinstance(source, Path) else source).read()
    assert m.state == "ready" and m.report
    return m.report


def queued(w: Window) -> dict[str, int]:
    return {t.job_type: t.queued for t in w.types}


def test_counts_times_failures_and_use(path):
    path.write_text(
        lines(
            event("queued", 300, 1),
            event("started", 290, 1),
            event("finished", 190, 1),
            event("queued", 200, 2),
            event("started", 170, 2, machine="tower"),
            event("finished", 150, 2, machine="tower", ok=False, code="no_speech"),
            event("queued", 60, 3, "photos"),
            event("queued", 50, 4, "photos"),
            event("queued", 40, 5, "photos"),
            event("started", 20, 5, "photos"),
            event("local", 10, job_type="photos-resize"),
            event("local", 10, job_type="photos-resize", ok=False),
        )
    )
    r = report(path)
    assert (r.waiting, r.running, r.silent, r.events, r.skipped) == (2, 1, 0, 12, 0)
    w = r.windows["24h"]
    assert queued(w) == {"photos": 3, "text": 2} and w.types[0].job_type == "photos"
    assert (w.queued, w.finished, w.failed, w.browser) == (5, 2, 1, 2)
    assert [(b.job_type, b.ok, b.failed) for b in w.browser_types] == [("photos-resize", 1, 1)]
    text = w.types[1]
    assert (text.wait.count, text.wait.median, text.wait.p95) == (2, 10, 30)
    assert (text.run.count, text.run.median, text.run.p95) == (2, 20, 100)
    assert (w.wait.count, w.wait.median) == (3, 20)
    assert [(f.code, f.count) for f in w.failures] == [("no_speech", 1)]
    places = [(p.machine, p.card, p.runs, p.failed, p.busy_seconds) for p in w.places]
    assert places == [("box", "RTX 3060", 1, 0, 100), ("tower", "RTX 3060", 1, 1, 20)]


def test_windows(path):
    ages = (HOUR, 2 * DAY, 20 * DAY, 200 * DAY)
    path.write_text(lines(*[event("queued", a, i) for i, a in enumerate(ages)]))
    assert [w.queued for w in report(path).windows.values()] == [1, 2, 3, 4]


def test_percentiles(path):
    runs = [(event("started", 1000, n), event("finished", 1000 - n, n)) for n in range(1, 101)]
    path.write_text(lines(*itertools.chain.from_iterable(runs)))
    run = report(path).windows["all"].run
    assert (run.median, run.p95) == (50, 95)


def test_order_and_repeats_do_not_matter(path):
    events = [
        event("queued", 300),
        event("started", 280),
        event("started", 200),
        event("finished", 220, ok=False, code="time_limit"),
        event("finished", 180),
        event("queued", 100, 2),
    ]
    path.write_text(lines(*events))
    expected = report(path)
    assert (expected.waiting, expected.windows["24h"].failed) == (1, 0)
    assert expected.windows["24h"].run.median == 100
    shuffled = events + events[:5]
    random.Random(4).shuffle(shuffled)
    path.write_text(lines(*shuffled))
    assert report(path).windows == expected.windows


def test_clocks_that_disagree_never_give_negative_times(path):
    path.write_text(lines(event("queued", 100), event("started", 105), event("finished", 110)))
    w = report(path).windows["24h"]
    assert (w.wait.median, w.run.median) == (0, 0)


def test_finish_without_a_start(path):
    path.write_text(lines(event("queued", 100), event("finished", 50, ok=False, code="cancelled")))
    r = report(path)
    w = r.windows["24h"]
    assert (r.waiting, r.running, w.failed, w.wait.count, w.run.count) == (0, 0, 1, 0, 0)


def test_job_that_never_finishes(path):
    path.write_text(
        lines(
            event("queued", 3 * DAY, 1),
            event("started", 2 * DAY, 1),
            event("queued", 2 * DAY, 2),
            event("queued", 2 * DAY, 3),
            event("started", HOUR, 3),
        )
    )
    reader = Reader(str(path))
    r = report(reader)
    assert (r.waiting, r.running, r.silent) == (0, 1, 2)
    append(path, lines(event("finished", MINUTE, 1)))
    r = report(reader)
    assert (r.silent, r.windows["24h"].finished) == (1, 1)


GOOD = event("finished", 100)


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        "[]",
        '"queued"',
        "{}",
        "[" * 3000,
        '{"v":1,"event":"queued"',
        json.dumps(GOOD | {"file": "holiday.mp4"}),
        json.dumps({k: v for k, v in GOOD.items() if k != "code"}),
        json.dumps(GOOD | {"v": 2}),
        json.dumps(GOOD | {"v": True}),
        json.dumps(GOOD | {"event": "deleted"}),
        json.dumps(GOOD | {"event": ["queued"]}),
        json.dumps(GOOD | {"at": "yesterday"}),
        json.dumps(GOOD | {"at": "2026-13-01T00:00:00Z"}),
        json.dumps(GOOD | {"at": "2026-12-26T04:00:00+01:00"}),
        json.dumps(GOOD | {"at": 1798000000}),
        json.dumps(GOOD | {"ref": "someone@example.com"}),
        json.dumps(GOOD | {"ref": "0123456789ABCDEF"}),
        json.dumps(GOOD | {"job_type": "Holiday video.mp4"}),
        json.dumps(GOOD | {"ok": "yes"}),
        json.dumps(GOOD | {"code": "cannot open /srv/x"}),
        json.dumps(GOOD | {"machine": None}),
        json.dumps(GOOD | {"card": "x" * 65}),
        json.dumps(event("queued", 1) | {"size": "12345"}),
        json.dumps(event("local", 1) | {"ref": "0" * 16}),
        json.dumps(GOOD | {"code": "x" * 20_000}),
    ],
)
def test_anything_else_is_skipped_and_counted(path, line):
    path.write_text(lines(event("queued", 50)) + line + "\n" + lines(event("queued", 40, 2)))
    r = report(path)
    assert (r.events, r.skipped, r.windows["all"].queued, r.windows["all"].finished) == (2, 1, 2, 0)


def test_half_written_last_line_is_read_once_complete(path):
    line = lines(event("queued", 10, 2))
    path.write_text(lines(event("queued", 50)) + line[:30])
    reader = Reader(str(path))
    assert (report(reader).events, report(reader).skipped) == (1, 0)
    append(path, line[30:])
    assert (report(reader).events, report(reader).skipped) == (2, 0)
    append(path, line[:30] + "\n")
    assert (report(reader).events, report(reader).skipped) == (2, 1)


def test_missing_then_created_then_removed(path):
    reader = Reader(str(path))
    assert reader.read() == Metrics(state="missing")
    path.write_text(lines(event("queued", 10)))
    assert report(reader).events == 1
    path.unlink()
    assert reader.read().state == "missing"
    assert Reader(str(path.parent / "no" / "folder.jsonl")).read().state == "missing"


def test_unreadable(path):
    path.write_text(lines(event("queued", 10)))
    path.chmod(0)
    m = Reader(str(path)).read()
    path.chmod(0o600)
    assert (m.state, m.detail) == ("error", "Permission denied")


def test_rotation_keeps_every_event_once(path):
    old = path.with_name(path.name + ".1")
    older = path.with_name(path.name + ".2.gz")
    path.write_text(lines(event("local", 90), event("queued", 80)))
    reader = Reader(str(path))
    assert report(reader).events == 2
    append(path, lines(event("started", 70)))
    path.rename(old)
    assert report(reader).events == 3
    path.write_text(lines(event("finished", 60)))
    r = report(reader)
    assert (r.events, r.windows["24h"].run.median, r.windows["24h"].browser) == (4, 10, 1)
    older.write_bytes(gzip.compress(old.read_bytes()))
    old.unlink()
    path.rename(old)
    path.write_text(lines(event("local", 5)))
    assert (report(reader).events, report(reader).windows["24h"].browser) == (5, 2)
    assert report(path).events == 5
    path.with_name(path.name + ".bak").write_text("junk\n")
    old.with_name(old.name + ".gz").write_bytes(b"half")
    assert (report(reader).events, report(reader).skipped) == (5, 0)


@pytest.mark.parametrize("after", [1, 40])
def test_truncated_in_place(path, after):
    path.write_text(lines(*[event("queued", 500, n) for n in range(10)]))
    reader = Reader(str(path))
    assert report(reader).events == 10
    path.write_text(lines(*[event("queued", 50, n) for n in range(after)]))
    assert report(reader).events == after


def test_broken_archive_is_an_error_not_a_wrong_count(path):
    path.write_text(lines(event("queued", 10)))
    archive = path.with_name(path.name + ".2.gz")
    whole = gzip.compress(lines(*[event("queued", n, n) for n in range(50)]).encode())
    for broken in (b"not gzip", whole[:100], whole[:40] + b"\xff" * 40 + whole[80:]):
        archive.write_bytes(broken)
        assert Reader(str(path)).read().state == "error"


def test_large_file_is_read_in_slices(path):
    path.write_text(lines(*[event("queued", 100, n) for n in range(5000)]))
    reader = Reader(str(path))
    seen = [reader.read(0)]
    while seen[-1].state == "reading":
        seen.append(reader.read(0))
    progress = [m.progress for m in seen]
    assert len(seen) > 5 and progress == sorted(progress) and progress[-1] == 1
    assert all(m.report is None for m in seen[:-1])
    assert seen[-1].report and seen[-1].report.events == 5000


def test_a_report_is_reused_for_a_moment(path, monkeypatch):
    monkeypatch.setattr(metrics, "REPORT_TTL", 60)
    path.write_text(lines(event("queued", 100)))
    reader = Reader(str(path))
    assert report(reader) is report(reader)


def test_cli(path, tmp_path):
    def run(text: str, *args: str):
        cfg = tmp_path / "ahost.toml"
        cfg.write_text(text)
        return CliRunner().invoke(app, ["job", "metrics", "-c", str(cfg), *args])

    on = f'[jobs]\nevents_file = "{path}"\n'
    off = run("")
    assert off.exit_code == 2 and "events_file" in off.output
    assert run(on).exit_code == 1
    path.write_text(lines(event("queued", 100), event("started", 90), event("finished", 10)) + "junk\n")
    out = run(on)
    assert out.exit_code == 0
    for part in ("0 waiting", "text", "10s / 10s", "1m20s / 1m20s", "box RTX 3060", "1 lines skipped"):
        assert part in out.stdout
    data = json.loads(run(on, "--json").stdout)
    assert data["state"] == "ready" and data["report"]["windows"]["7d"]["finished"] == 1


def test_example_config_has_every_jobs_key_in_the_right_section():
    text = (Path(__file__).parent.parent / "config" / "ahost.example.toml").read_text()
    jobs = Config.model_validate(tomllib.loads(text.replace("# events_file", "events_file"))).jobs
    assert jobs.events_file and jobs.networks == []
