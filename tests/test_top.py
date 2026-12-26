import io
import os
import pty
import re
import select
import signal
import stat
import subprocess
import sys
import termios
import time
from itertools import pairwise
from pathlib import Path

import pytest
from fakenomad import FakeNomad
from rich.color import Color, ColorSystem
from rich.console import Console
from rich.style import Style
from typer.testing import CliRunner

from ahost import gpu
from ahost.cli import app
from ahost.config import Config
from ahost.gpu import GpuError, LiveGpu
from ahost.jobs import service
from ahost.jobs.nomad import Disk, HostStats, NomadError, unique_disks
from ahost.top import draw, local, monitor
from ahost.top.draw import ASCII, BLOCKS, CONSOLE, Glyphs
from ahost.top.machine import Painter
from ahost.top.monitor import Monitor
from ahost.top.theme import COLORS_16, COLORS_256, GRADIENT, TRUECOLOR, Ramp, Theme, theme_for
from ahost.top.view import render

LOCAL_GPU = "GPU-11111111-aaaa-bbbb-cccc-000000000001"
SPARE_GPU = "GPU-11111111-aaaa-bbbb-cccc-000000000002"
FAR_GPU = "GPU-22222222-aaaa-bbbb-cccc-000000000001"
GB = 2**30
RUN = "train-20261225-130501"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeNomad:
    fake = FakeNomad()
    monkeypatch.setattr(service, "client", lambda _cfg: fake.reader())
    monkeypatch.setattr(service, "compute_units", list)
    here = HostStats(
        cores=[50.0] * 32,
        mem_total=128 * GB,
        mem_available=71 * GB,
        mem_cached=38 * GB,
        swap_total=16 * GB,
        swap_used=GB,
        disks=[Disk(mount="/", used=612 * GB, total=931 * GB)],
        uptime=90000,
        load=(1.5, 2.5, 3.5),
        disk_read=5 * 2**20,
        disk_write=2**20,
        net_down=12 * 2**20,
        net_up=3 * 2**20,
    )
    monkeypatch.setattr(monitor, "LocalReader", lambda: lambda: here)
    cards = [
        LiveGpu(0, LOCAL_GPU, "NVIDIA GeForce RTX 4090", 71, 17820, 24564, 64, 318, 450),
        LiveGpu(1, SPARE_GPU, "NVIDIA GeForce RTX 4090", 0, 12, 24564, 35, 22, 450),
    ]
    monkeypatch.setattr(monitor, "live", lambda: cards)
    return fake


def _cfg(tmp_path: Path, enabled: bool = True) -> Config:
    apps = tmp_path / "apps"
    apps.mkdir(exist_ok=True)
    (apps / "chat.toml").write_text(
        f'name = "chat"\nworkdir = "/srv/chat"\ncommand = "run"\ngpus = ["{LOCAL_GPU}"]\n'
    )
    return Config.model_validate(
        {"paths": {"apps_dir": str(apps)}, "jobs": {"enabled": enabled, "ahost_node": "box"}}
    )


def _cluster(fake: FakeNomad) -> dict:
    fake.add_node("box", gpus=[LOCAL_GPU, SPARE_GPU])
    far = fake.add_node("tower", gpus=[FAR_GPU])
    fake.set_stats(far, cpu=(20.0, 40.0), gpus={FAR_GPU: (93, 19800, 24576, 77)})
    _job(fake, RUN, "tower", gpus=[FAR_GPU])
    return far


def _job(fake: FakeNomad, rid: str, node: str | None = None, **kw) -> None:
    fake.client().register(
        {
            "ID": rid,
            "Type": "batch",
            "Datacenters": ["*"],
            "TaskGroups": [],
            "Priority": 50,
            "Meta": {"ahost": "job", "ahost_job": rid.rsplit("-", 2)[0]},
        }
    )
    if node:
        fake.place(rid, node, **kw)


def _read(cfg: Config) -> tuple[Monitor, monitor.Frame]:
    m = Monitor(cfg, 2)
    m.poll(wait=True)
    return m, m.tick()


def _text(frame: monitor.Frame, width: int = 120, height: int = 40, g: Glyphs = BLOCKS) -> list[str]:
    console = Console(width=width, height=height, file=io.StringIO(), color_system=None)
    console.print(render(frame, width, height, g))
    return console.file.getvalue().splitlines()


def test_frame_has_every_machine_gpu_and_run(tmp_path: Path, fake: FakeNomad):
    _cluster(fake)
    _, frame = _read(_cfg(tmp_path))
    box, tower = frame.machines
    assert (box.name, box.state, box.stats.cpu_percent) == ("box", "online", 50)
    assert [(g.label, g.name, g.util, g.in_use) for g in box.gpus] == [
        ("0", "RTX 4090", 71, True),
        ("1", "RTX 4090", 0, False),
    ]
    far = tower.stats
    assert (tower.state, far.cores, far.mem_available, far.mem_total) == (
        "online",
        [20, 40],
        48 * GB,
        64 * GB,
    )
    assert far.mem_cached == 40 * GB
    assert far.disks == [Disk(mount="/", used=400 * GB, total=1000 * GB)]
    assert (far.net_down, far.disk_read, far.load, far.swap_total) == (None, None, None, None)
    card = tower.gpus[0]
    assert (card.util, card.used_mib, card.total_mib, card.temp) == (93, 19800, 24576, 77)
    assert (card.power, card.power_limit) == (341, 350)
    assert card.in_use
    assert [(v.run.id, v.gpus) for v in frame.runs] == [(RUN, ["0"])]
    assert (frame.jobs, frame.warnings, frame.queue_note) == ("ok", [], "")


def test_only_get_requests_are_sent(tmp_path: Path, fake: FakeNomad):
    _cluster(fake)
    fake.calls.clear()
    _read(_cfg(tmp_path))
    assert {method for method, _, _ in fake.calls} == {"GET"}


def test_nomad_down_keeps_the_last_reading_and_recovers(tmp_path: Path, fake: FakeNomad):
    _cluster(fake)
    m, _ = _read(_cfg(tmp_path))
    fake.down = True
    m.poll(wait=True)
    frame = m.tick()
    box, tower = frame.machines
    assert box.state == "online"
    assert (tower.state, tower.stats.cpu_percent, tower.cpu_history) == ("stale", 30, [30, None])
    assert tower.note.startswith("Nomad is not reachable, last reading ")
    assert frame.jobs == "stale"
    assert [v.run.id for v in frame.runs] == [RUN]
    assert any("Nomad is not reachable, last reading" in line for line in _text(frame))
    fake.down = False
    m.poll(wait=True)
    m.poll(wait=True)
    frame = m.tick()
    assert (frame.jobs, frame.machines[1].state) == ("ok", "online")
    assert frame.machines[1].cpu_history == [30, None, 30]


def test_nomad_down_from_the_start_still_shows_this_machine(tmp_path: Path, fake: FakeNomad):
    fake.down = True
    _, frame = _read(_cfg(tmp_path))
    assert [(m.name, m.state, len(m.gpus)) for m in frame.machines] == [("box", "online", 2)]
    assert frame.queue_note == "Nomad is not reachable, no reading yet"


def test_one_machine_without_connection_does_not_hide_the_rest(tmp_path: Path, fake: FakeNomad):
    far = _cluster(fake)
    m, _ = _read(_cfg(tmp_path))
    del fake.stats[far["ID"]]
    m.poll(wait=True)
    tower = m.tick().machines[1]
    assert (tower.state, tower.stats.cpu_percent) == ("stale", 30)
    assert tower.note.startswith("Nomad has no connection to it, last reading ")


def test_offline_machine_and_its_replacement(tmp_path: Path, fake: FakeNomad):
    far = _cluster(fake)
    m, _ = _read(_cfg(tmp_path))
    far["Status"] = "down"
    m.poll(wait=True)
    tower = m.tick().machines[1]
    assert tower.state == "offline"
    assert tower.note.startswith("last reading ")
    fake.set_stats(fake.add_node("tower"))
    m.poll(wait=True)
    assert [(x.name, x.state) for x in m.tick().machines] == [("box", "online"), ("tower", "online")]


def test_a_source_that_hangs_goes_stale(monkeypatch: pytest.MonkeyPatch):
    source = monitor.Source(lambda: 1, max_age=5)
    source.poll()
    source.wait()
    assert source.fresh
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + 6)
    assert not source.fresh
    assert source.note().startswith("no answer, last reading ")


def test_refused_token(tmp_path: Path, fake: FakeNomad, monkeypatch: pytest.MonkeyPatch):
    def refuse(_cfg):
        raise NomadError(403, "Permission denied")

    monkeypatch.setattr(service, "client", refuse)
    _, frame = _read(_cfg(tmp_path))
    assert frame.queue_note == "Nomad refused the token, no reading yet"


@pytest.mark.skipif(not Path("/proc/stat").exists(), reason="reads /proc")
def test_reading_this_machine():
    read = local.LocalReader()
    read()
    stats = read()
    assert stats.cores
    assert 0 <= stats.cpu_percent <= 100
    assert 0 < stats.mem_available < stats.mem_total
    assert all(rate >= 0 for rate in (stats.net_down, stats.net_up, stats.disk_read, stats.disk_write))
    assert all(0 <= d.used <= d.total for d in stats.disks)


def test_jobs_off(tmp_path: Path, fake: FakeNomad):
    _, frame = _read(_cfg(tmp_path, enabled=False))
    assert fake.calls == []
    assert [g.in_use for g in frame.machines[0].gpus] == [True, False]
    text = "\n".join(_text(frame))
    assert "Jobs are off" in text
    assert "in use" in text


def test_nvidia_smi_failure_is_a_warning(tmp_path: Path, fake: FakeNomad, monkeypatch: pytest.MonkeyPatch):
    _cluster(fake)

    def broken():
        raise GpuError("nvidia-smi does not answer")

    monkeypatch.setattr(monitor, "live", broken)
    _, frame = _read(_cfg(tmp_path))
    assert frame.warnings == ["GPUs of this machine: nvidia-smi does not answer, no reading yet"]
    assert [(g.util, g.fresh) for g in frame.machines[0].gpus] == [(None, False)] * 2
    assert "nvidia-smi does not answer" in _text(frame)[1]


def test_broken_app_manifest_is_a_warning(tmp_path: Path, fake: FakeNomad):
    cfg = _cfg(tmp_path)
    (tmp_path / "apps" / "bad.toml").write_text("nope")
    _, frame = _read(cfg)
    assert frame.warnings == ["broken app manifests, their GPUs may look free: bad"]


def test_history_is_bounded_and_forgets_removed_machines(tmp_path: Path, fake: FakeNomad):
    _cluster(fake)
    m, _ = _read(_cfg(tmp_path))
    m.max_age = 10**6
    for _ in range(monitor.HISTORY + 10):
        frame = m.tick()
    assert len(frame.machines[0].cpu_history) == monitor.HISTORY
    fake.nodes.pop()
    m.poll(wait=True)
    m.tick()
    assert len(m._history) == 5
    assert m.remote == {}


def _busy(tmp_path: Path, fake: FakeNomad) -> monitor.Frame:
    _cluster(fake)
    for i in range(30):
        _job(fake, f"wait-20261225-1400{i:02}")
    for i in range(20):
        _job(fake, f"old-20261225-1200{i:02}", "tower", exit_code=i % 2 * 3)
    return _read(_cfg(tmp_path))[1]


@pytest.mark.parametrize("glyphs", [BLOCKS, CONSOLE, ASCII])
@pytest.mark.parametrize("down", [False, True])
@pytest.mark.parametrize(
    "size",
    [
        (1, 1),
        (5, 3),
        (20, 4),
        (39, 9),
        (40, 12),
        (60, 20),
        (80, 24),
        (120, 40),
        (170, 50),
        (240, 67),
        (320, 90),
        (480, 135),
    ],
)
def test_frame_fits_any_terminal(
    tmp_path: Path, fake: FakeNomad, size: tuple[int, int], down: bool, glyphs: Glyphs
):
    fake.down = False
    frame = _busy(tmp_path, fake)
    if down:
        for m in frame.machines:
            m.state, m.note, m.stats = "stale", "Nomad is not reachable, no reading yet", None
        frame.jobs, frame.queue_note = "stale", "Nomad is not reachable, no reading yet"
        frame.warnings = ["GPUs of this machine: nvidia-smi does not answer, no reading yet"]
    width, height = size
    lines = _text(frame, width, height, glyphs)
    assert len(lines) <= height
    assert max(len(line) for line in lines) <= width


def test_queue_shows_active_and_finished_when_short_of_room(tmp_path: Path, fake: FakeNomad):
    frame = _busy(tmp_path, fake)
    text = "\n".join(_text(frame, 120, 40))
    assert "1 running  30 waiting  10 failed  10 done" in text
    assert RUN in text
    assert "wait-20261225-140000" in text
    assert "failed     old-" in text
    assert "more" in text


def test_80x24_with_two_machines_keeps_the_graphs(tmp_path: Path, fake: FakeNomad):
    _cluster(fake)
    text = "\n".join(_text(_read(_cfg(tmp_path))[1], 80, 24))
    for part in ("box  online", "tower  online", "cpu 50%", "71%", "in use", "free", "queue"):
        assert part in text


def test_each_machine_has_its_own_boxes(tmp_path: Path, fake: FakeNomad):
    _cluster(fake)
    lines = _text(_read(_cfg(tmp_path))[1], 200, 56)
    middle = next(line for line in lines if " mem " in line)
    assert middle.count(" mem ") == middle.count(" disk ") == middle.count(" net ") == 2
    text = "\n".join(lines)
    here = (
        "up 1d 1h",
        "32 threads",
        "load 1.50 2.50 3.50",
        "r 5.0M/s w 1.0M/s",
        "down 12.0M/s",
        "gpu1 RTX 4090",
    )
    there = ("2 threads", "io n/a", "not reported by Nomad", "77C  341/350W", "19.3/24G")
    for part in (*here, *there):
        assert part in text
    assert (text.count("in use"), text.count(" free ")) == (2, 1)
    assert "chat" not in text
    assert text.count(RUN) == 1
    assert lines[-1].startswith("╰")
    assert next(i for i, line in enumerate(lines) if "queue" in line) > lines.index(middle)


def test_detail_goes_before_graphs(tmp_path: Path, fake: FakeNomad):
    _cluster(fake)
    frame = _read(_cfg(tmp_path))[1]

    def has(width: int, height: int) -> tuple[bool, bool, bool]:
        text = "\n".join(_text(frame, width, height))
        return (
            " 31 " in text,
            " disk " in text,
            "cpu 50%" in text and any(c in text for c in "▂▃▄▅▆▇█"),
        )

    assert has(200, 56) == (True, True, True)
    assert has(120, 30) == (False, True, True)
    assert has(120, 24) == (False, False, True)


def _tall(lines: list[str], title: str) -> int:
    top = next(i for i, line in enumerate(lines) if f"╭─ {title}" in line)
    column = lines[top].index(f"╭─ {title}")
    return next(i for i in range(top, len(lines)) if lines[i][column] == "╰") - top + 1


@pytest.mark.parametrize("size", [(160, 45), (170, 50), (200, 60), (240, 67), (320, 90)])
def test_tall_screens_keep_cpu_short_and_give_the_queue_its_share(
    tmp_path: Path, fake: FakeNomad, size: tuple[int, int]
):
    _cluster(fake)
    lines = _text(_read(_cfg(tmp_path))[1], *size)
    assert 10 <= _tall(lines, "cpu") <= max(10, size[1] // 6)
    assert 0.25 <= _tall(lines, "queue") / size[1] <= 0.34
    assert " 31 " in "\n".join(lines)


@pytest.mark.parametrize("size", [(100, 37), (120, 40), (128, 48)])
def test_a_full_queue_keeps_its_share_on_smaller_screens(
    tmp_path: Path, fake: FakeNomad, size: tuple[int, int]
):
    lines = _text(_busy(tmp_path, fake), *size)
    assert _tall(lines, "queue") >= size[1] * 0.29


def test_queue_rows_sets_the_room_for_runs(tmp_path: Path, fake: FakeNomad):
    frame = _busy(tmp_path, fake)

    def lines(rows: int, height: int = 60) -> list[str]:
        console = Console(width=200, height=height, file=io.StringIO(), color_system=None)
        console.print(render(frame, 200, height, queue_rows=rows))
        return console.file.getvalue().splitlines()

    for rows in (2, 5, 25):
        assert _tall(lines(rows), "queue") == rows + 3
    crowded = "\n".join(lines(500, 30))
    assert "box " in crowded
    assert "tower " in crowded
    assert len(lines(500, 30)) == 30


def _fills(frame: monitor.Frame, theme: Theme, g: Glyphs) -> list[set[str]]:
    found = []
    for line in render(frame, 200, 60, g, theme).renderables:
        spans = [(line.plain[s.start : s.end], str(s.style)) for s in line.spans]
        found.append(
            {
                style
                for text, style in spans
                if set(text) & set("▁▂▃▄▅▆▇█▀▔━=")
                or (text.strip("─") == "" and style not in (theme.line, "bright_black"))
            }
        )
    return found


@pytest.mark.parametrize("theme", [TRUECOLOR, COLORS_256, COLORS_16])
@pytest.mark.parametrize("g", [BLOCKS, CONSOLE])
def test_every_graph_and_bar_is_one_colour(tmp_path: Path, fake: FakeNomad, theme: Theme, g: Glyphs):
    _cluster(fake)
    frame = _read(_cfg(tmp_path))[1]
    for m in frame.machines:
        m.cpu_history = [0.0, 40.0, 70.0, 100.0]
        for card in m.gpus:
            card.history = [0.0, 40.0, 70.0, 100.0]
    parts = {k: v.colors for k, v in vars(theme).items() if isinstance(v, Ramp)}
    assert {len(colors) for colors in parts.values()} == {1}
    allowed = {colors[0] for colors in parts.values()}
    used = set().union(*_fills(frame, theme, g))
    assert used <= allowed
    assert {theme.cpu.at(0), theme.gpu.at(0), theme.mem.at(0), theme.disk.at(0)} <= used


def test_high_values_colour_the_number_only(tmp_path: Path, fake: FakeNomad):
    painter = Painter(_read(_cfg(tmp_path))[1], CONSOLE, COLORS_16)
    assert [painter._tone(v, True, "cyan") for v in (None, 74, 75, 90)] == [
        "bold cyan",
        "bold cyan",
        "bold bright_yellow",
        "bold bright_red",
    ]
    assert painter._tone(99, False) == "bright_black"


def test_gradient_is_for_truecolor_only():
    assert theme_for("truecolor") is TRUECOLOR
    assert theme_for("truecolor", True) is GRADIENT
    assert theme_for("standard", True) is COLORS_16
    assert theme_for("256", True) is COLORS_256


def test_control_characters_never_reach_the_terminal(tmp_path: Path, fake: FakeNomad):
    fake.add_node("bad\x1b]0;x\x07[red]name", status="down")
    text = "\n".join(_text(_read(_cfg(tmp_path))[1]))
    assert "\x1b" not in text
    assert "\x07" not in text
    assert "[red]name" in text


def _plot(history: list[float | None], width: int, rows: int, g: Glyphs) -> list[str]:
    lines = draw.graph(history, width, rows, TRUECOLOR.cpu, g, interval=draw.WINDOW, ticks=len(history))
    return [line.plain for line in lines]


def test_graph_keeps_a_floor_where_there_is_nothing_to_show():
    assert _plot([0, 50, 100, None], 4, 2, CONSOLE) == ["  █ ", "─██─"]
    assert _plot([0, 50, 100, None], 4, 2, BLOCKS) == [" ▁█ ", "▁██▁"]


@pytest.mark.parametrize(("g", "floor"), [(BLOCKS, "▁"), (CONSOLE, "─"), (ASCII, "_")])
@pytest.mark.parametrize("history", [[], [0.0], [0.0] * 500])
def test_idle_and_new_graphs_have_a_floor_across_the_whole_width(g: Glyphs, floor: str, history: list):
    assert _plot(history, 30, 4, g) == [" " * 30] * 3 + [floor * 30]


@pytest.mark.parametrize("g", [BLOCKS, CONSOLE, ASCII])
def test_graphs_are_solid(g: Glyphs):
    history = [float(v) for v in range(101)]
    for below in (False, True):
        lines = draw.graph(history, 101, 6, TRUECOLOR.cpu, g, interval=3, ticks=101, below=below)
        assert set("".join(line.plain for line in lines)) <= set(" _─▁▂▃▄▅▆▇█▀▔#")
        rows = [line.plain for line in (lines[::-1] if below else lines)]
        full = g.levels[-1]
        for upper, lower in pairwise(rows):
            assert all(b == full for a, b in zip(upper, lower, strict=True) if a != " ")


def test_low_values_stand_out_from_zero():
    zero, one, three, nine = (_plot([v] * 40, 40, 8, BLOCKS) for v in (0.0, 1.0, 3.0, 9.0))
    assert len({tuple(p) for p in (zero, one, three, nine)}) == 4
    assert _plot([0.0] * 40, 40, 1, BLOCKS) != _plot([3.0] * 40, 40, 1, BLOCKS)


def test_whole_cells_round_to_the_nearest_row():
    heights = [sum("█" in row for row in _plot([v], 1, 8, CONSOLE)) for v in (0, 5, 7, 50, 95, 100)]
    assert heights == [0, 0, 1, 4, 8, 8]


def test_first_sample_comes_in_from_the_right():
    assert _plot([80.0], 6, 1, CONSOLE) == ["─────█"]


def test_light_traffic_fills_its_own_scale(tmp_path: Path, fake: FakeNomad):
    frame = _read(_cfg(tmp_path))[1]
    machine = frame.machines[0]
    machine.stats = machine.stats.model_copy(update={"net_down": 200.0, "net_up": 0.0})
    machine.down_history, machine.up_history = [100.0, 200.0], [0.0, 0.0]
    lines = Painter(frame, BLOCKS, TRUECOLOR).net(machine, 40, 8)
    text = [line.plain for line in lines]
    assert text[1].startswith("│ up ")
    small = Painter(frame, BLOCKS, TRUECOLOR).net(machine, 28, 8)
    assert small[-2].plain == "│ down 200B/s  peak 200B/s │"
    assert text[3][2:-2] == "▁" * 36
    assert text[4][-4:-2] == "██"
    assert text[5][-4:-2] == " █"
    assert text[-2].startswith("│ down ")


@pytest.mark.parametrize(
    ("g", "axis", "bar"), [(BLOCKS, "▁", "██"), (CONSOLE, "─", "██"), (ASCII, "_", "##")]
)
def test_net_draws_up_above_and_down_below_one_axis(
    tmp_path: Path, fake: FakeNomad, g: Glyphs, axis: str, bar: str
):
    frame = _read(_cfg(tmp_path))[1]
    machine = frame.machines[0]
    painter = Painter(frame, g, TRUECOLOR)

    def chart(up: float, down: float) -> list[str]:
        machine.up_history, machine.down_history, frame.ticks = [up], [down], 1
        return [line.plain[2:-2] for line in painter.net(machine, 40, 8)][2:-2]

    flat, empty = axis * 36, " " * 36
    assert chart(0, 0) == [empty, flat, empty, empty]
    assert chart(9e6, 0)[1:] == [axis * 35 + bar[0], empty, empty]
    assert chart(9e6, 0)[0].strip()
    assert chart(0, 300)[:3] == [empty, flat, " " * 35 + bar[1]]
    assert chart(0, 300)[3].strip()


def test_buckets_do_not_shift_between_ticks():
    history = [float(i % 7) for i in range(400)]
    a = draw.buckets(history[:300], 40, 2, 300)
    b = draw.buckets(history[:304], 40, 2, 304)
    assert a[1:] == b[:-1]


def test_glyphs_match_the_terminal():
    assert draw.glyphs_for("utf-8", "linux") is CONSOLE
    assert draw.glyphs_for("utf-8", "xterm-256color") is BLOCKS
    assert draw.glyphs_for("ascii", "xterm") is ASCII


def _smi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    exe = tmp_path / "nvidia-smi"
    exe.write_text(f"#!/bin/sh\n{script}\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")


def test_live_gpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _smi(
        tmp_path,
        monkeypatch,
        "echo '0, GPU-a, NVIDIA RTX, 5, 100, 24564, 41, 55.5, 450';"
        "echo '1, GPU-b, X, [N/A], 1, 2, 3, [N/A], [N/A]'",
    )
    first, second = gpu.live()
    assert first == LiveGpu(0, "GPU-a", "NVIDIA RTX", 5, 100, 24564, 41, 55.5, 450)
    assert (second.util, second.power) == (None, None)


def test_live_gpus_reports_driver_trouble(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _smi(tmp_path, monkeypatch, "echo 'Driver/library version mismatch'; exit 18")
    with pytest.raises(GpuError, match="version mismatch"):
        gpu.live()


def test_no_nvidia_smi_means_no_gpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert gpu.live() == []


def _config_file(tmp_path: Path) -> Path:
    (tmp_path / "apps").mkdir(exist_ok=True)
    path = tmp_path / "ahost.toml"
    path.write_text(
        f'[paths]\napps_dir = "{tmp_path}/apps"\n[jobs]\nenabled = true\nnomad_addr = "http://127.0.0.1:9"\n'
    )
    return path


def test_once_prints_one_frame(tmp_path: Path, fake: FakeNomad):
    env = {"COLUMNS": "100", "LINES": "30"}
    result = CliRunner().invoke(app, ["top", "--once", "-c", str(_config_file(tmp_path))], env=env)
    assert result.exit_code == 0
    assert result.output.startswith(" ahost")
    assert "queue" in result.output


BOXES = ("box", "cpu", "mem", "disk", "net", "gpu0", "gpu1", "queue")
SGR = r"\x1b\[([\d;]*)m"


def _once(tmp_path: Path, env: dict[str, str], *args: str) -> str:
    base = {"COLUMNS": "170", "LINES": "50", "FORCE_COLOR": "1", "NO_COLOR": "", "COLORTERM": ""}
    command = ["top", "--once", "-c", str(_config_file(tmp_path)), *args]
    result = CliRunner().invoke(app, command, env=base | env, color=True)
    assert result.exit_code == 0
    return result.output


def _borders(output: str) -> set[str]:
    return set(re.findall(rf"{SGR}[╭╮╰╯┌┐└┘│+|]", output))


def _headings(output: str) -> dict[str, str]:
    found = {}
    for color, name in re.findall(rf"[╭┌+][─-]\x1b\[0m {SGR}(\w+)", output):
        found.setdefault(name, color)
    return found


def _codes(style: str) -> str:
    return re.match(SGR, Style.parse(style).render("x", color_system=ColorSystem.TRUECOLOR))[1]


@pytest.fixture
def named(monkeypatch: pytest.MonkeyPatch, fake: FakeNomad) -> FakeNomad:
    monkeypatch.setattr(service, "ahost_node", lambda _cfg: "box")
    return fake


@pytest.mark.parametrize(
    ("env", "theme", "system"),
    [
        ({"TERM": "linux"}, COLORS_16, ColorSystem.STANDARD),
        ({"TERM": "linux", "COLORTERM": "truecolor"}, COLORS_16, ColorSystem.STANDARD),
        ({"TERM": "xterm"}, COLORS_16, ColorSystem.STANDARD),
        ({"TERM": "xterm-256color"}, COLORS_256, ColorSystem.EIGHT_BIT),
        ({"TERM": "tmux-256color"}, COLORS_256, ColorSystem.EIGHT_BIT),
        ({"TERM": "xterm-256color", "COLORTERM": "truecolor"}, TRUECOLOR, ColorSystem.TRUECOLOR),
    ],
)
def test_one_border_colour_and_a_heading_colour_per_box(
    tmp_path: Path, named: FakeNomad, env: dict[str, str], theme: Theme, system: ColorSystem
):
    out = _once(tmp_path, env)
    assert _borders(out) == {_codes(theme.line)}
    titles = [
        getattr(theme, f"{n}_title") for n in ("frame", "cpu", "mem", "disk", "net", "gpu", "gpu", "queue")
    ]
    codes = [_codes(t) for t in titles]
    assert _headings(out) == dict(zip(BOXES, codes, strict=True))
    assert len(set(codes)) == len(BOXES) - 1
    kinds = {"38;2" if ";2;" in c else "38;5" if "38;" in c else "16" for c in re.findall(SGR, out) if c}
    assert kinds <= {"16", {1: "16", 2: "38;5", 3: "38;2"}[system.value]}


@pytest.mark.parametrize(
    ("choice", "code"), [("truecolor", "1;38;2;34;168;160"), ("256", "1;38;5;37"), ("16", "1;36")]
)
def test_color_option_beats_the_terminal(tmp_path: Path, named: FakeNomad, choice: str, code: str):
    env = {"TERM": "linux", "NO_COLOR": "1"}
    assert _headings(_once(tmp_path, env, "--color", choice))["cpu"] == code


@pytest.mark.parametrize(
    ("env", "args"),
    [({"TERM": "dumb"}, ()), ({"TERM": "linux"}, ("--color", "none")), ({"FORCE_COLOR": ""}, ())],
)
def test_without_colour_the_frame_is_plain_and_aligned(
    tmp_path: Path, named: FakeNomad, env: dict[str, str], args: tuple[str, ...]
):
    out = _once(tmp_path, env, *args)
    assert "\x1b" not in out
    assert {len(line) for line in out.splitlines()} == {170}


def test_no_color_drops_every_colour(tmp_path: Path, named: FakeNomad):
    out = _once(tmp_path, {"TERM": "linux", "NO_COLOR": "1"})
    assert set(re.findall(SGR, out)) <= {"0", "1"}


def test_linux_console_gets_only_characters_its_fonts_have(tmp_path: Path, named: FakeNomad):
    plain = re.sub(SGR, "", _once(tmp_path, {"TERM": "linux"}))
    assert {c for c in plain if not c.isascii()} <= set("┌┐└┘─│·█")
    assert "┌" in plain
    blocks = re.sub(SGR, "", _once(tmp_path, {"TERM": "linux"}, "--glyphs", "blocks"))
    assert "▁" in blocks


def _on_linux_console(color: str) -> tuple[int, bool]:
    c = Color.parse(color)
    if c.type.name == "STANDARD":
        return c.number % 8, c.number > 7
    r, g, b = c.get_truecolor()
    most = max(r, g, b)
    hue = sum(bit for bit, v in ((1, r), (2, g), (4, b)) if v > most // 2)
    return hue, most > 0xAA


@pytest.mark.parametrize("theme", [TRUECOLOR, COLORS_256, COLORS_16])
def test_no_heading_or_graph_turns_white_on_a_linux_console(theme: Theme):
    names = ("cpu", "mem", "disk", "net", "gpu", "queue")
    headings = [_on_linux_console(Style.parse(getattr(theme, f"{n}_title")).color.name) for n in names]
    ramps = [_on_linux_console(c) for v in vars(theme).values() if isinstance(v, Ramp) for c in v.colors]
    assert not {hue for hue, _ in headings + ramps} & {0, 7}
    assert len({hue for hue, _ in headings}) >= 5


def test_without_a_terminal_it_asks_for_once(tmp_path: Path):
    result = CliRunner().invoke(app, ["top", "-c", str(_config_file(tmp_path))])
    assert result.exit_code == 2
    assert "--once" in result.output


def _mode(fd: int) -> list:
    mode = termios.tcgetattr(fd)
    mode[3] &= ~getattr(termios, "PENDIN", 0)
    return mode


@pytest.mark.parametrize("how", ["q", "\x03", "TERM", "resize"])
def test_full_screen_session_restores_the_terminal(tmp_path: Path, how: str):
    master, slave = pty.openpty()
    termios.tcsetwinsize(slave, (30, 100))
    before = _mode(slave)
    cmd = [sys.executable, "-m", "ahost.cli", "top", "--interval", "0.5", "-c", str(_config_file(tmp_path))]
    env = os.environ | {"TERM": "xterm-256color"}
    child = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True)
    out = bytearray()

    def read_until(what: bytes, start: int = 0) -> None:
        deadline = time.monotonic() + 20
        while what not in out[start:]:
            assert time.monotonic() < deadline, out.decode(errors="replace")
            if select.select([master], [], [], 0.2)[0]:
                out.extend(os.read(master, 65536))

    try:
        read_until(b"Nomad is not reachable")
        if how == "resize":
            seen = len(out)
            termios.tcsetwinsize(slave, (12, 45))
            read_until(b"queue", seen)
            how = "q"
        if how in ("TERM", "\x03"):
            child.send_signal(signal.SIGTERM if how == "TERM" else signal.SIGINT)
        else:
            os.write(master, how.encode())
        read_until(b"\x1b[?1049l")
        assert child.wait(10) == 0
        assert _mode(slave) == before
        assert b"Traceback" not in out
        assert b"\x1b[?25h" in out
    finally:
        child.kill()
        os.close(master)
        os.close(slave)


def test_disks_are_listed_once_and_loops_left_out():
    root, data = Disk(mount="/", used=1, total=10), Disk(mount="/data", used=1, total=99)
    again = Disk(mount="/var/lib/docker/x", used=1, total=10)
    snap, empty = Disk(mount="/snap/x", used=1, total=1), Disk(mount="/e", used=0, total=0)
    found = [
        ("/dev/a", again),
        ("/dev/b", data),
        ("/dev/loop3", snap),
        ("/dev/c", empty),
        ("/dev/a", root),
    ]
    assert unique_disks(found) == [root, data]


def test_proc_parsers():
    stats = "259 0 nvme0n1 9 9 9 9 9 9 9 9 9 9 9\n259 2 nvme0n1p2 10 0 2000 5 20 0 4000 9 0 1 1"
    assert local.parse_diskstats(stats, {"nvme0n1p2"}) == (2000 * 512, 4000 * 512)
    counts = "Inter-| Receive | Transmit\n face |bytes |bytes\n"
    counts += "    lo: 7 0 0 0 0 0 0 0 7 0 0 0 0 0 0 0\n"
    counts += "  eth0:100 0 0 0 0 0 0 0 40 0 0 0 0 0 0 0\nveth1: 5 0 0 0 0 0 0 0 5 0 0 0 0 0 0 0"
    assert local.parse_netdev(counts, {"eth0"}) == (100, 40)
    assert local.parse_netdev(counts, set()) == (105, 45)
    mounts = "/dev/sda1 /my\\040disk ext4 rw 0 0\nproc /proc proc rw 0 0\nserver:/x /x nfs4 rw 0 0"
    assert local.parse_mounts(mounts) == [("/dev/sda1", "/my disk")]
