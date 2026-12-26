from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakenomad import FakeNomad
from fastapi.testclient import TestClient

from ahost.api import app as api_app
from ahost.api import auth, live, system
from ahost.config import Config
from ahost.gpu import LiveGpu
from ahost.jobs import service
from ahost.jobs.nomad import Disk, HostStats
from ahost.top import monitor

H = {"X-AHost": "1"}
GB = 2**30
APP_GPU = "GPU-aaaaaaaa-0000-0000-0000-000000000001"
FREE_GPU = "GPU-aaaaaaaa-0000-0000-0000-000000000002"
FAR_GPU = "GPU-bbbbbbbb-0000-0000-0000-000000000001"
RUN = "train-20261225-130501"


def _register(fake: FakeNomad, rid: str) -> None:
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


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    apps = tmp_path / "apps"
    apps.mkdir()
    (apps / "chat.toml").write_text(
        f'name = "chat"\nworkdir = "/srv/chat"\ncommand = "run"\ngpus = ["{APP_GPU}"]\n'
    )
    cfg = Config.model_validate(
        {
            "paths": {"apps_dir": str(apps), "state_dir": str(tmp_path / "state")},
            "jobs": {"enabled": True, "ahost_node": "alpha"},
        }
    )
    fake = FakeNomad()
    fake.add_node("alpha", gpus=[APP_GPU, FREE_GPU])
    far = fake.add_node("beta", gpus=[FAR_GPU], address="192.0.2.20")
    fake.set_stats(far, cpu=(20.0, 40.0), gpus={FAR_GPU: (93, 19800, 24576, 77)})
    _register(fake, RUN)
    fake.place(RUN, "beta", gpus=[FAR_GPU])
    here = HostStats(
        cores=[50.0, 30.0],
        mem_total=128 * GB,
        mem_available=71 * GB,
        mem_cached=38 * GB,
        disks=[Disk(mount="/", used=612 * GB, total=931 * GB)],
        load=(1.5, 2.5, 3.5),
        net_down=12e6,
        net_up=3e6,
    )
    cards = [
        LiveGpu(0, APP_GPU, "NVIDIA GeForce RTX 4090", 71, 17820, 24564, 64, 318, 450),
        LiveGpu(1, FREE_GPU, "NVIDIA GeForce RTX 4090", 0, 12, 24564, 35, 22, 450),
    ]
    monkeypatch.setattr(service, "client", lambda _cfg: fake.reader())
    monkeypatch.setattr(service, "compute_units", list)
    monkeypatch.setattr(monitor, "LocalReader", lambda: lambda: here)
    monkeypatch.setattr(monitor, "live", lambda: cards)
    monkeypatch.setattr(live.Feed, "start", lambda _feed: None)
    monkeypatch.setattr(live, "CLUSTER_EVERY", 0.0)
    monkeypatch.setattr(live, "CPU_SPAN", 0.0)
    feed = live.Feed(live.LiveMonitor(cfg))
    store = auth.Store(cfg)
    store.add_user("someone", "correct horse battery")
    http = TestClient(api_app.create_app(cfg, store, feed), base_url="https://testserver")
    return SimpleNamespace(http=http, feed=feed, fake=fake, far=far, cfg=cfg)


def _read(e: SimpleNamespace) -> None:
    e.feed.monitor.poll(wait=True)
    e.feed.sample()


def _get(e: SimpleNamespace, since: float = 0.0) -> dict:
    body = {"username": "someone", "password": "correct horse battery"}
    assert e.http.post("/api/auth/login", json=body, headers=H).status_code == 200
    r = e.http.get("/api/live", params={"since": since})
    assert r.status_code == 200, r.text
    return r.json()


def test_needs_sign_in(env):
    _read(env)
    r = env.http.get("/api/live")
    assert (r.status_code, r.json()) == (401, {"detail": "not signed in"})
    assert not env.feed.watched


def test_shows_every_machine_what_holds_each_gpu_and_the_queue(env):
    _read(env)
    v = _get(env)
    alpha, beta = v["machines"]
    assert (alpha["name"], alpha["state"], alpha["ahost"], alpha["cores"]) == (
        "alpha",
        "online",
        True,
        [50, 30],
    )
    assert (alpha["load"], alpha["net_down"], alpha["net_up"]) == ([1.5, 2.5, 3.5], 12e6, 3e6)
    assert [(g["util"], g["temp"], g["power"], g["holder"]) for g in alpha["gpus"]] == [
        (71, 64, 318, {"kind": "app", "name": "chat"}),
        (0, 35, 22, None),
    ]
    assert (beta["state"], beta["ahost"], beta["address"], beta["net_down"]) == (
        "online",
        False,
        "192.0.2.20",
        None,
    )
    assert beta["gpus"][0]["holder"] == {"kind": "job", "name": RUN}
    assert v["counts"] == {"running": 1}
    assert [(r["id"], r["machine"], r["gpus"]) for r in v["runs"]] == [(RUN, "beta", ["0"])]
    history = v["history"]["machines"]
    assert (history["alpha"]["cpu"], history["alpha"]["gpu0.util"], history["beta"]["gpu0.temp"]) == (
        [40],
        [71],
        [77],
    )


def test_an_offline_machine_is_a_state_not_an_error(env):
    _read(env)
    env.far["Status"] = "down"
    _read(env)
    v = _get(env)
    assert [(m["name"], m["state"]) for m in v["machines"]] == [("alpha", "online"), ("beta", "offline")]
    assert v["history"]["machines"]["beta"]["cpu"] == [30, None]


def test_nomad_down_keeps_this_machine(env, monkeypatch: pytest.MonkeyPatch):
    env.fake.down = True
    _read(env)
    v = _get(env)
    assert [(m["name"], m["state"]) for m in v["machines"]] == [("alpha", "online")]
    assert (v["jobs"], v["runs"]) == ("stale", [])
    assert "Nomad is not reachable" in v["queue_note"]


def test_history_is_bounded(env, monkeypatch: pytest.MonkeyPatch):
    env.feed.monitor.poll(wait=True)
    for _ in range(live.SAMPLES + 25):
        env.feed.sample()
    assert len(env.feed._samples) == live.SAMPLES
    h = _get(env)["history"]
    assert len(h["at"]) == len(h["machines"]["alpha"]["cpu"]) == live.SAMPLES
    monkeypatch.setattr(live.time, "time", lambda: h["at"][-1] + 10 * live.WINDOW)
    assert env.feed.view().history.at == []


def test_since_sends_only_what_is_new(env):
    _read(env)
    first = _get(env)["history"]["at"]
    time.sleep(0.01)
    _read(env)
    later = _get(env, since=first[-1])["history"]
    assert len(later["at"]) == len(later["machines"]["alpha"]["cpu"]) == 1
    assert later["at"][0] > first[-1]
    assert _get(env, since=later["at"][0])["history"] == {"at": [], "machines": {}}


def test_finished_runs_are_bounded(env):
    for i in range(live.RECENT_RUNS + 5):
        rid = f"crunch-20261225-1200{i:02}"
        _register(env.fake, rid)
        env.fake.place(rid, "beta", status="complete")
    _read(env)
    v = _get(env)
    assert v["counts"]["done"] == live.RECENT_RUNS + 5
    assert [r["state"] for r in v["runs"]] == ["running"] + ["done"] * live.RECENT_RUNS


def test_before_the_first_reading(env):
    v = _get(env)
    assert (v["machines"], v["runs"], v["history"]) == ([], [], {"at": [], "machines": {}})


def test_two_cpu_readings_never_share_a_moment(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(live, "CPU_SPAN", 0.05)
    system_prev = {"t": time.monotonic(), "stat": None}
    monkeypatch.setattr(system, "_prev", system_prev)
    before = time.monotonic()
    assert live.take_cpu_turn(lambda x: x, "read") == "read"
    assert time.monotonic() - before >= 0.04


def test_the_feed_reads_by_itself_and_stops():
    class Quiet:
        cfg = Config()

        def __init__(self) -> None:
            self.polls = 0

        def poll(self) -> None:
            self.polls += 1
            if self.polls == 1:
                raise OSError("first one fails")

        def tick(self) -> monitor.Frame:
            return monitor.Frame(now=time.time(), interval=1, ticks=1, machines=[], jobs="off", runs=[])

        def nodes(self) -> list:
            return []

    feed = live.Feed(Quiet())
    feed.watch()
    deadline = time.monotonic() + 5
    while not feed.view().history.at and time.monotonic() < deadline:
        time.sleep(0.05)
    feed.stop()
    feed._thread.join(timeout=5)
    assert feed.view().history.at
    assert not feed._thread.is_alive()
