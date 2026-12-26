from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fakenomad import FakeNomad, use_helper_in_process
from fastapi.testclient import TestClient

from ahost.api import app as api_app
from ahost.api import auth
from ahost.config import Config
from ahost.jobs import service
from ahost.jobs.nomad import NomadClient

H = {"X-AHost": "1"}
GPU_A = "GPU-aaaaaaaa-0000-0000-0000-000000000001"
GPU_B = "GPU-bbbbbbbb-0000-0000-0000-000000000002"
TOKEN = "not-a-real-token"


def _build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool) -> SimpleNamespace:
    jobs = tmp_path / "apps" / "jobs"
    jobs.mkdir(parents=True)
    (jobs / "crunch.toml").write_text('name = "crunch"\nimage = "busybox"\n')
    (jobs / "train.toml").write_text('name = "train"\nimage = "trainer"\ngpus = 1\n')
    (jobs / "broken.toml").write_text('name = "broken"\n')
    cfg = Config.model_validate(
        {
            "paths": {"apps_dir": str(tmp_path / "apps"), "state_dir": str(tmp_path / "state")},
            "run": {"default_user": "me"},
            "jobs": {"enabled": enabled, "ahost_node": "box", "output_root": str(tmp_path)},
        }
    )
    fake = FakeNomad()
    fake.add_node("box", gpus=[GPU_A])
    fake.add_node("tower", gpus=[GPU_B], address="192.0.2.20")
    monkeypatch.setenv("NOMAD_TOKEN", TOKEN)
    calls = use_helper_in_process(monkeypatch, cfg, fake)
    store = auth.Store(cfg)
    store.add_user("anto", "correct horse battery")
    http = TestClient(api_app.create_app(cfg, store), base_url="https://testserver")
    return SimpleNamespace(http=http, fake=fake, helper_calls=calls)


def _login(http: TestClient) -> None:
    body = {"username": "anto", "password": "correct horse battery"}
    assert http.post("/api/auth/login", json=body, headers=H).status_code == 200


@pytest.fixture
def anonymous(tmp_path, monkeypatch):
    return _build(tmp_path, monkeypatch, True)


@pytest.fixture
def env(anonymous):
    _login(anonymous.http)
    return anonymous


@pytest.fixture
def disabled(tmp_path, monkeypatch):
    e = _build(tmp_path, monkeypatch, False)
    _login(e.http)
    return e


def _submit(e: SimpleNamespace, name: str = "crunch") -> dict:
    r = e.http.post("/api/jobs", json={"name": name}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


GETS = ["/api/machines", "/api/jobs", "/api/jobs/x", "/api/jobs/x/logs"]
RID = "x-20261225-000000"
POSTS = ["/api/jobs", f"/api/jobs/{RID}/cancel", f"/api/jobs/{RID}/retry"]


def test_needs_sign_in(anonymous):
    for path in [*GETS, "/api/job-metrics"]:
        assert anonymous.http.get(path).status_code == 401
    for path in POSTS:
        assert anonymous.http.post(path, json={"name": "crunch"}, headers=H).status_code == 401
    assert anonymous.fake.calls == []


def test_changes_need_the_ahost_header(env):
    for path in POSTS:
        assert env.http.post(path, json={"name": "crunch"}).status_code == 403
    assert env.fake.calls == []


def test_machines(env):
    machines = {m["name"]: m for m in env.http.get("/api/machines").json()["machines"]}
    assert set(machines) == {"box", "tower"}
    assert machines["box"]["ahost"] and not machines["tower"]["ahost"]
    assert machines["tower"]["address"] == "192.0.2.20"
    gpu = machines["tower"]["gpus"][0]
    assert (gpu["uuid"], gpu["healthy"], gpu["holder"]) == (GPU_B, True, None)


def test_machine_shows_the_run_holding_a_card(env):
    run = _submit(env, "train")
    env.fake.place(run["id"], "tower", gpus=[GPU_B])
    machines = {m["name"]: m for m in env.http.get("/api/machines").json()["machines"]}
    assert machines["tower"]["gpus"][0]["holder"] == {"kind": "job", "name": run["id"]}
    assert machines["box"]["gpus"][0]["holder"] is None


def test_card_pinned_to_an_app_is_shown_and_not_offered(env, tmp_path):
    app = f'name = "chat"\nworkdir = "/tmp"\ncommand = "run"\ngpus = ["{GPU_A}"]\n'
    (tmp_path / "apps" / "chat.toml").write_text(app)
    env.fake.nodes = [n for n in env.fake.nodes if n["Name"] == "box"]
    gpu = env.http.get("/api/machines").json()["machines"][0]["gpus"][0]
    assert gpu["holder"] == {"kind": "app", "name": "chat"}
    r = env.http.post("/api/jobs", json={"name": "train"}, headers=H)
    assert r.status_code == 409 and "GPU" in r.json()["detail"]
    assert env.fake.jobs == {}


def test_submit_list_and_read(env):
    run = _submit(env)
    assert (run["job"], run["state"], run["machine"]) == ("crunch", "waiting", None)
    env.fake.place(run["id"], "box")
    body = env.http.get("/api/jobs").json()
    assert body["enabled"] is True
    assert body["specs"] == ["crunch", "train"]
    assert list(body["invalid"]) == ["broken"]
    assert [(r["id"], r["state"], r["machine"]) for r in body["runs"]] == [(run["id"], "running", "box")]
    assert env.http.get(f"/api/jobs/{run['id']}").json() == body["runs"][0]


def test_logs_by_kind(env):
    rid = _submit(env)["id"]
    assert env.http.get(f"/api/jobs/{rid}/logs").json() == {"text": ""}
    env.fake.place(rid, "box", exit_code=0, stdout="hello\n", stderr="warn\n")
    assert env.http.get(f"/api/jobs/{rid}/logs").json() == {"text": "hello\n"}
    assert env.http.get(f"/api/jobs/{rid}/logs?kind=stderr").json() == {"text": "warn\n"}
    assert env.http.get(f"/api/jobs/{rid}/logs?kind=secrets").status_code == 422


def test_cancel_then_retry(env):
    rid = _submit(env)["id"]
    env.fake.place(rid, "box")
    early = env.http.post(f"/api/jobs/{rid}/retry", headers=H)
    assert early.status_code == 409 and "still running" in early.json()["detail"]
    assert env.http.post(f"/api/jobs/{rid}/cancel", headers=H).json() == {"ok": True}
    assert env.http.get(f"/api/jobs/{rid}").json()["state"] == "cancelled"
    again = env.http.post(f"/api/jobs/{rid}/retry", headers=H).json()
    assert again["id"] != rid and (again["job"], again["state"]) == ("crunch", "waiting")


def test_changes_go_through_the_helper_without_a_password_prompt(env):
    rid = _submit(env)["id"]
    env.http.post(f"/api/jobs/{rid}/cancel", headers=H)
    env.http.post(f"/api/jobs/{rid}/retry", headers=H)
    assert env.helper_calls == [
        ("job-submit", "crunch", False),
        ("job-cancel", rid, False),
        ("job-retry", rid, False),
    ]


@pytest.mark.parametrize("name", ["../crunch", "-n", "crunch\n", "a\u0000b", "Crunch", "c" * 5000, ""])
def test_hostile_names_never_reach_the_helper(env, name):
    r = env.http.post("/api/jobs", json={"name": name}, headers=H)
    assert r.status_code == 404
    assert env.helper_calls == []


def test_cancel_finished_run_conflicts(env):
    rid = _submit(env)["id"]
    env.fake.place(rid, "box", exit_code=0)
    r = env.http.post(f"/api/jobs/{rid}/cancel", headers=H)
    assert r.status_code == 409 and "already done" in r.json()["detail"]


def test_unknown_run_and_manifest(env):
    assert env.http.get("/api/jobs/ghost-1").status_code == 404
    assert env.http.get("/api/jobs/ghost-1/logs").status_code == 404
    assert env.http.post("/api/jobs/ghost-20261225-000000/cancel", headers=H).status_code == 404
    assert env.http.post("/api/jobs/ghost-20261225-000000/retry", headers=H).status_code == 404
    assert env.http.post("/api/jobs", json={"name": "ghost"}, headers=H).status_code == 404


def test_submit_body_and_broken_manifest(env):
    assert env.http.post("/api/jobs", json={}, headers=H).status_code == 422
    r = env.http.post("/api/jobs", json={"name": "broken"}, headers=H)
    assert r.status_code == 409 and "invalid job manifest" in r.json()["detail"]


def test_disabled(disabled):
    assert disabled.http.get("/api/machines").json() == {"machines": []}
    assert disabled.http.get("/api/jobs").json() == {"runs": [], "specs": [], "invalid": {}, "enabled": False}
    assert disabled.http.get("/api/jobs/x").status_code == 404
    assert disabled.http.get("/api/jobs/x/logs").status_code == 404
    for path in POSTS:
        assert disabled.http.post(path, json={"name": "crunch"}, headers=H).status_code == 409
    assert disabled.fake.calls == []


def test_nomad_unreachable(env):
    env.fake.down = True
    for path in GETS:
        r = env.http.get(path)
        assert r.status_code == 503 and "not reachable" in r.json()["detail"]
    for path in POSTS:
        assert env.http.post(path, json={"name": "crunch"}, headers=H).status_code == 503


@pytest.mark.parametrize(("status", "expected"), [(403, 503), (500, 503), (404, 404), (400, 502)])
def test_nomad_errors(env, monkeypatch, status, expected):
    message = f"upstream said no to {TOKEN}" if expected == 503 else "upstream said no"
    broken = NomadClient("http://fake:4646", TOKEN, transport=lambda *_: (status, message))
    monkeypatch.setattr(service, "client", lambda _cfg: broken)
    r = env.http.get("/api/jobs")
    assert r.status_code == expected
    assert TOKEN not in r.text


def test_metrics_off_missing_and_ready(tmp_path, monkeypatch):
    def state(events_file: str | None) -> dict:
        cfg = Config.model_validate(
            {"paths": {"state_dir": str(tmp_path / "state")}, "jobs": {"events_file": events_file}}
        )
        store = auth.Store(cfg)
        if not store.verify("anto", "correct horse battery"):
            store.add_user("anto", "correct horse battery")
        http = TestClient(api_app.create_app(cfg, store), base_url="https://testserver")
        _login(http)
        r = http.get("/api/job-metrics")
        assert r.status_code == 200
        return r.json()

    path = tmp_path / "events.jsonl"
    assert state(None)["state"] == "off"
    assert state(str(path))["state"] == "missing"
    path.write_text(
        '{"v":1,"event":"local","at":"2026-12-26T04:00:00Z","job_type":"photos-resize","ok":true}\n'
    )
    assert state(str(path))["report"]["windows"]["all"]["browser"] == 1


def test_a_submit_cannot_pick_the_network(env):
    for extra in ({"network": "jobs-out"}, {"network_mode": "host"}, {"dns": ["192.0.2.1"]}):
        r = env.http.post("/api/jobs", json={"name": "crunch"} | extra, headers=H)
        assert r.status_code == 200
        assert env.helper_calls[-1] == ("job-submit", "crunch", False)
        docker = env.fake.jobs[r.json()["id"]]["TaskGroups"][0]["Tasks"][0]["Config"]
        assert not {"network_mode", "dns_servers"} & docker.keys()
