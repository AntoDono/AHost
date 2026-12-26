import copy
import os
import time
from pathlib import Path

import pytest
from fakenomad import FakeNomad, use_helper_in_process

from ahost.config import Config
from ahost.jobs import actions, nomad, privileged, service, translate

ADDR = os.environ.get("AHOST_TEST_NOMAD", "")
TOKENS = Path(os.environ.get("AHOST_TEST_NOMAD_TOKENS", ""))
UNKNOWN = "00000000-0000-0000-0000-000000000000"

pytestmark = pytest.mark.skipif(not ADDR, reason="run it with tools/nomad_dev_test.py <nomad binary>")


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    jobs = tmp_path / "apps" / "jobs"
    jobs.mkdir(parents=True)
    for name, script, extra in (
        ("ok", "echo out; echo err >&2", ""),
        ("bad", "exit 3", "retries = 1\n"),
        ("long", "sleep 60", ""),
        ("wide", "true", "cores = 4096\n"),
        ("ticket", "echo $ORDER_ID | tr a-f A-F; echo $ORDER_ID", ""),
        ("chatty", "yes | head -c 3000000; echo; echo last", ""),
    ):
        (jobs / f"{name}.toml").write_text(
            f'name = "{name}"\nimage = "x"\nmemory = "64m"\n'
            f'command = "/bin/sh"\nargs = ["-c", "{script}"]\n{extra}'
        )
    (tmp_path / "out").mkdir()
    monkeypatch.setattr(service, "to_nomad", _raw_exec)
    cfg = Config.model_validate(
        {
            "paths": {"apps_dir": str(tmp_path / "apps")},
            "jobs": {
                "enabled": True,
                "nomad_addr": ADDR,
                "datacenter": "*",
                "output_root": str(tmp_path / "out"),
                "token_file": str(TOKENS / "nomad.token"),
                "submit_token_file": str(TOKENS / "nomad-submit.token"),
            },
        }
    )
    real_reader, real_writer = service.client, privileged.client
    use_helper_in_process(monkeypatch, cfg, FakeNomad())
    monkeypatch.setattr(service, "client", real_reader)
    monkeypatch.setattr(privileged, "client", real_writer)
    monkeypatch.setattr(privileged, "check_listener", lambda _cfg: None)
    return cfg


def _raw_exec(*args) -> dict:
    job = copy.deepcopy(translate.to_nomad(*args))
    task = job["TaskGroups"][0]["Tasks"][0]
    task["Driver"] = "raw_exec"
    del task["User"]
    task["Config"] = {k: task["Config"][k] for k in ("command", "args")}
    if task["Resources"]["Cores"] == 1:
        task["Resources"] = {"CPU": 50, "MemoryMB": 64}
    return job


def _until(cfg: Config, run_id: str, *states: str) -> service.Run:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        run = service.run(cfg, run_id)
        if run.state in states:
            return run
        time.sleep(0.3)
    raise AssertionError(f"{run_id} is {run.state}, wanted {states}")


def test_done_with_logs(cfg: Config):
    run = _until(cfg, actions.submit("ok").id, "done", "failed")
    assert (run.state, run.exit_code) == ("done", 0)
    assert run.submitted <= run.started <= run.finished
    assert service.logs(cfg, run.id, "stdout") == "out\n"
    assert service.logs(cfg, run.id, "stderr") == "err\n"
    assert run.id in [r.id for r in service.queue(cfg)]


def test_order_reaches_the_job_and_stays_hidden(cfg: Config):
    order = "0123456789abcdef" * 2
    run = _until(cfg, actions.submit("ticket", order=order).id, "done", "failed")
    assert service.logs(cfg, run.id, "stdout") == f"{order.upper()}\n<order>\n"
    assert order not in run.model_dump_json()
    with pytest.raises(service.JobError, match="new order"):
        actions.retry(run.id)
    with pytest.raises(service.NotFound, match="of job ok"):
        actions.cancel(run.id, job="ok")


def test_failed_after_its_retry(cfg: Config):
    run = _until(cfg, actions.submit("bad").id, "failed", "done")
    assert (run.state, run.exit_code) == ("failed", 3)
    assert len(service.client(cfg).allocations(run.id)) == 2


def test_cancel_running_then_retry(cfg: Config):
    run = _until(cfg, actions.submit("long").id, "running")
    actions.cancel(run.id)
    assert _until(cfg, run.id, "cancelled").finished
    again = actions.retry(run.id)
    assert again.id != run.id
    actions.cancel(again.id)
    _until(cfg, again.id, "cancelled")


def test_unplaceable_run_waits_and_can_be_cancelled(cfg: Config):
    run = actions.submit("wide")
    time.sleep(1)
    assert service.run(cfg, run.id).state == "waiting"
    actions.cancel(run.id)
    assert service.run(cfg, run.id).state == "cancelled"


def test_logs_are_the_tail(cfg: Config):
    run = _until(cfg, actions.submit("chatty").id, "done", "failed")
    text = service.logs(cfg, run.id, "stdout")
    assert text.endswith("\nlast\n")
    assert len(text) <= nomad.LOG_TAIL_BYTES


def test_same_run_id_is_never_overwritten(cfg: Config):
    run = actions.submit("ok")
    job = _raw_exec(service.spec(cfg, "ok"), run.id, cfg.jobs, None)
    with pytest.raises(nomad.NomadError):
        privileged.client(cfg).register(job)


def test_docker_payload_is_accepted(cfg: Config):
    client = privileged.client(cfg)
    spec = service.spec(cfg, "ok").model_copy(update={"gpus": 1, "machine": "nowhere"})
    run_id = translate.run_id("docker-check")
    client.register(translate.to_nomad(spec, run_id, cfg.jobs, {"Name": "nvidia/gpu", "Count": 1}))
    assert service.run(cfg, run_id).state == "waiting"
    actions.cancel(run_id)


def test_machines(cfg: Config):
    machines = service.machines(cfg)
    assert [m.online for m in machines] == [True]
    assert machines[0].cores > 0
    assert machines[0].memory_mb > 0


def test_read_token_reads_host_stats(cfg: Config):
    reader = service.client(cfg)
    node = reader.nodes()[0]
    stats = reader.host_stats(node.id)
    assert stats.cpu_percent is not None
    assert 0 <= stats.cpu_percent <= 100
    assert len(stats.cores) == os.cpu_count()
    assert 0 < stats.mem_available < stats.mem_total
    assert 0 <= stats.mem_cached < stats.mem_total
    assert all(0 <= d.used <= d.total for d in stats.disks)
    assert stats.disks[0].mount == "/"
    assert stats.uptime
    assert (stats.net_down, stats.net_up, stats.disk_read, stats.load, stats.swap_total) == (None,) * 5
    with pytest.raises(nomad.NomadError) as unknown:
        reader.host_stats(UNKNOWN)
    assert unknown.value.status == 404


def _status(client: nomad.NomadClient, method: str, path: str, body: dict | None = None) -> int:
    try:
        client._call(method, path, body)
    except nomad.NomadError as e:
        return e.status
    return 200


def _raw_job(name: str) -> dict:
    config = {"image": "x", "devices": [{"host_path": "/dev/sda"}], "volumes": ["/:/host"]}
    task = {"Name": "t", "Driver": "docker", "Config": config}
    groups = [{"Name": "g", "Tasks": [task]}]
    return {"Job": {"ID": name, "Name": name, "Type": "batch", "Datacenters": ["*"], "TaskGroups": groups}}


def test_dashboard_token_can_only_read(cfg: Config):
    run = _until(cfg, actions.submit("long").id, "running")
    reader = service.client(cfg)
    alloc = reader.allocations(run.id)[0].id
    node = reader.nodes()[0].id
    job = f"/v1/job/{run.id}"
    drain = {"NodeID": node, "DrainSpec": {"Deadline": 1}}
    refused = {
        "submit": ("POST", "/v1/jobs", _raw_job("evil")),
        "update": ("POST", job, _raw_job(run.id)),
        "stop": ("DELETE", job, None),
        "purge": ("DELETE", f"{job}?purge=true", None),
        "plan": ("POST", f"{job}/plan", _raw_job(run.id)),
        "dispatch": ("POST", f"{job}/dispatch", {}),
        "evaluate": ("POST", f"{job}/evaluate", {"JobID": run.id}),
        "scale": ("POST", f"{job}/scale", {"Count": 2, "Target": {"Group": "run"}}),
        "alloc stop": ("POST", f"/v1/allocation/{alloc}/stop", {}),
        "alloc restart": ("POST", f"/v1/client/allocation/{alloc}/restart", {}),
        "alloc files": ("GET", f"/v1/client/fs/ls/{alloc}?path=/", None),
        "drain": ("POST", f"/v1/node/{node}/drain", drain),
        "eligibility": ("POST", f"/v1/node/{node}/eligibility", {"Eligibility": "ineligible"}),
        "read ACLs": ("GET", "/v1/acl/tokens", None),
        "create token": ("POST", "/v1/acl/token", {"Name": "x", "Type": "management"}),
        "variables": ("PUT", "/v1/var/x", {"Path": "x", "Items": {"a": "b"}}),
        "agent": ("GET", "/v1/agent/self", None),
    }
    assert {what: _status(reader, *req) for what, req in refused.items()} == dict.fromkeys(refused, 403)
    assert service.run(cfg, run.id).state == "running"
    actions.cancel(run.id)
    _until(cfg, run.id, "cancelled")


def test_submit_token_stays_out_of_nomads_administration(cfg: Config):
    writer = privileged.client(cfg)
    node = writer.nodes()[0].id
    refused = [
        ("GET", "/v1/acl/tokens", None),
        ("POST", "/v1/acl/token", {"Name": "x", "Type": "management"}),
        ("POST", f"/v1/node/{node}/eligibility", {"Eligibility": "ineligible"}),
        ("PUT", "/v1/system/gc", None),
    ]
    assert [_status(writer, *req) for req in refused] == [403] * len(refused)


def test_a_wrong_token_gets_nothing(cfg: Config):
    stranger = nomad.NomadClient(ADDR, UNKNOWN)
    assert _status(stranger, "POST", "/v1/jobs", _raw_job("evil")) == 403
    assert _status(stranger, "GET", "/v1/nodes") == 403
    node = service.client(cfg).nodes()[0].id
    assert _status(stranger, "GET", f"/v1/client/stats?node_id={node}") == 403
