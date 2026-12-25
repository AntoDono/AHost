import io
import os
import pty
import select
import signal
import stat
import subprocess
import sys
import termios
import time
from pathlib import Path

import pytest
from fakenomad import FakeNomad
from rich.console import Console
from typer.testing import CliRunner

from ahost import gpu
from ahost.cli import app
from ahost.config import Config
from ahost.gpu import GpuError, LiveGpu
from ahost.jobs import service
from ahost.jobs.nomad import HostStats, NomadError
from ahost.top import monitor, view
from ahost.top.monitor import Monitor
from ahost.top.view import ASCII, CONSOLE, FULL, Glyphs, render

LOCAL_GPU = "GPU-11111111-aaaa-bbbb-cccc-000000000001"
SPARE_GPU = "GPU-11111111-aaaa-bbbb-cccc-000000000002"
FAR_GPU = "GPU-22222222-aaaa-bbbb-cccc-000000000001"
RUN = "train-20261225-130501"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeNomad:
    fake = FakeNomad()
    monkeypatch.setattr(service, "client", lambda _cfg: fake.reader())
    monkeypatch.setattr(service, "compute_units", list)
    monkeypatch.setattr(
        monitor, "read_local", lambda: HostStats(cpu_percent=50, mem_used=2**34, mem_total=2**35, gpus=[])
    )
    cards = [
        LiveGpu(0, LOCAL_GPU, "NVIDIA GeForce RTX 4090", 71, 17820, 24564, 64),
        LiveGpu(1, SPARE_GPU, "NVIDIA GeForce RTX 4090", 0, 12, 24564, 35),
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


def _text(frame: monitor.Frame, width: int = 120, height: int = 40, g: Glyphs = FULL) -> list[str]:
    console = Console(width=width, height=height, file=io.StringIO(), color_system=None)
    console.print(render(frame, width, height, g))
    return console.file.getvalue().splitlines()


def test_frame_has_every_machine_gpu_holder_and_run(tmp_path: Path, fake: FakeNomad):
    _cluster(fake)
    _, frame = _read(_cfg(tmp_path))
    box, tower = frame.machines
    assert (box.name, box.state, box.cpu) == ("box", "online", 50)
    assert [(g.label, g.name, g.util, g.holder) for g in box.gpus] == [
        ("0", "RTX 4090", 71, {"kind": "app", "name": "chat"}),
        ("1", "RTX 4090", 0, None),
    ]
    assert (tower.state, tower.cpu, tower.mem_used, tower.mem_total) == ("online", 30, 2**34, 2**36)
    card = tower.gpus[0]
    assert (card.util, card.used_mib, card.total_mib, card.temp) == (93, 19800, 24576, 77)
    assert card.holder == {"kind": "job", "name": RUN}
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
    assert (tower.state, tower.cpu, tower.cpu_history) == ("stale", 30, [30, None])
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
    assert (tower.state, tower.cpu) == ("stale", 30)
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
    stats = monitor.read_local()
    assert stats.cpu_percent is not None
    assert 0 <= stats.cpu_percent <= 100
    assert 0 < stats.mem_used < stats.mem_total


def test_jobs_off(tmp_path: Path, fake: FakeNomad):
    _, frame = _read(_cfg(tmp_path, enabled=False))
    assert fake.calls == []
    assert [g.holder for g in frame.machines[0].gpus] == [{"kind": "app", "name": "chat"}, None]
    text = "\n".join(_text(frame))
    assert "Jobs are off" in text
    assert "app chat" in text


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
    assert len(m._history) == 3
    assert m.remote == {}


def _busy(tmp_path: Path, fake: FakeNomad) -> monitor.Frame:
    _cluster(fake)
    for i in range(30):
        _job(fake, f"wait-20261225-1400{i:02}")
    for i in range(20):
        _job(fake, f"old-20261225-1200{i:02}", "tower", exit_code=i % 2 * 3)
    return _read(_cfg(tmp_path))[1]


@pytest.mark.parametrize("glyphs", [FULL, CONSOLE, ASCII])
@pytest.mark.parametrize("down", [False, True])
@pytest.mark.parametrize(
    "size", [(1, 1), (5, 3), (20, 4), (39, 9), (40, 12), (60, 20), (80, 24), (120, 40), (240, 67)]
)
def test_frame_fits_any_terminal(
    tmp_path: Path, fake: FakeNomad, size: tuple[int, int], down: bool, glyphs: Glyphs
):
    fake.down = False
    frame = _busy(tmp_path, fake)
    if down:
        for m in frame.machines:
            m.state, m.note, m.cpu, m.mem_total = (
                "stale",
                "Nomad is not reachable, no reading yet",
                None,
                None,
            )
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
    for part in (
        "box  online",
        "tower  online",
        "CPU  50%",
        "GPU 0 RTX 4090  app chat",
        "71% ",
        "job train",
        "QUEUE",
    ):
        assert part in text


def test_control_characters_never_reach_the_terminal(tmp_path: Path, fake: FakeNomad):
    fake.add_node("bad\x1b]0;x\x07[red]name", status="down")
    text = "\n".join(_text(_read(_cfg(tmp_path))[1]))
    assert "\x1b" not in text
    assert "\x07" not in text
    assert "[red]name" in text


def test_graph_shows_height_and_gaps():
    assert view.graph([0, 50, 100, None], 2, FULL) == ["  █ ", "▁██ "]
    assert view.graph([100], 1, ASCII) == ["#"]


def test_buckets_do_not_shift_between_ticks():
    history = [float(i % 7) for i in range(400)]
    a = view.buckets(history[:300], 40, 2, 300)
    b = view.buckets(history[:304], 40, 2, 304)
    assert a[1:] == b[:-1]


def test_glyphs_match_the_terminal():
    assert view.glyphs_for("utf-8", "linux") is CONSOLE
    assert view.glyphs_for("utf-8", "xterm-256color") is FULL
    assert view.glyphs_for("ascii", "xterm") is ASCII


def _smi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    exe = tmp_path / "nvidia-smi"
    exe.write_text(f"#!/bin/sh\n{script}\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")


def test_live_gpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _smi(
        tmp_path,
        monkeypatch,
        "echo '0, GPU-a, NVIDIA RTX, 5, 100, 24564, 41'; echo '1, GPU-b, X, [N/A], 1, 2, 3'",
    )
    first, second = gpu.live()
    assert first == LiveGpu(0, "GPU-a", "NVIDIA RTX", 5, 100, 24564, 41)
    assert second.util is None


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
    assert result.output.startswith("AHOST")
    assert "QUEUE" in result.output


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
            read_until(b"QUEUE", seen)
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
