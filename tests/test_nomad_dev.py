import copy
import os
import time
from pathlib import Path

import pytest

from ahost.config import Config
from ahost.jobs import nomad, service, translate

ADDR = os.environ.get("AHOST_TEST_NOMAD", "")

pytestmark = pytest.mark.skipif(not ADDR, reason="set AHOST_TEST_NOMAD to a `nomad agent -dev` address")


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    jobs = tmp_path / "apps" / "jobs"
    jobs.mkdir(parents=True)
    for name, script, extra in (
        ("ok", "echo out; echo err >&2", ""),
        ("bad", "exit 3", "retries = 1\n"),
        ("long", "sleep 60", ""),
        ("wide", "true", "cores = 4096\n"),
        ("chatty", "yes | head -c 3000000; echo; echo last", ""),
    ):
        (jobs / f"{name}.toml").write_text(
            f'name = "{name}"\nimage = "x"\nmemory = "64m"\n'
            f'command = "/bin/sh"\nargs = ["-c", "{script}"]\n{extra}'
        )
    monkeypatch.setattr(service, "to_nomad", _raw_exec)
    return Config.model_validate(
        {
            "paths": {"apps_dir": str(tmp_path / "apps")},
            "jobs": {"enabled": True, "nomad_addr": ADDR, "datacenter": "*", "output_root": str(tmp_path)},
        }
    )


def _raw_exec(*args) -> dict:
    job = copy.deepcopy(translate.to_nomad(*args))
    task = job["TaskGroups"][0]["Tasks"][0]
    task["Driver"] = "raw_exec"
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
    run = _until(cfg, service.submit(cfg, "ok").id, "done", "failed")
    assert (run.state, run.exit_code) == ("done", 0)
    assert run.submitted <= run.started <= run.finished
    assert service.logs(cfg, run.id, "stdout") == "out\n"
    assert service.logs(cfg, run.id, "stderr") == "err\n"
    assert run.id in [r.id for r in service.queue(cfg)]


def test_failed_after_its_retry(cfg: Config):
    run = _until(cfg, service.submit(cfg, "bad").id, "failed", "done")
    assert (run.state, run.exit_code) == ("failed", 3)
    assert len(service.client(cfg).allocations(run.id)) == 2


def test_cancel_running_then_retry(cfg: Config):
    run = _until(cfg, service.submit(cfg, "long").id, "running")
    service.cancel(cfg, run.id)
    assert _until(cfg, run.id, "cancelled").finished
    again = service.retry(cfg, run.id)
    assert again.id != run.id
    service.cancel(cfg, again.id)
    _until(cfg, again.id, "cancelled")


def test_unplaceable_run_waits_and_can_be_cancelled(cfg: Config):
    run = service.submit(cfg, "wide")
    time.sleep(1)
    assert service.run(cfg, run.id).state == "waiting"
    service.cancel(cfg, run.id)
    assert service.run(cfg, run.id).state == "cancelled"


def test_logs_are_the_tail(cfg: Config):
    run = _until(cfg, service.submit(cfg, "chatty").id, "done", "failed")
    text = service.logs(cfg, run.id, "stdout")
    assert text.endswith("\nlast\n")
    assert len(text) <= nomad.LOG_TAIL_BYTES


def test_same_run_id_is_never_overwritten(cfg: Config):
    run = service.submit(cfg, "ok")
    job = _raw_exec(service.spec(cfg, "ok"), run.id, cfg.jobs, None)
    with pytest.raises(nomad.NomadError):
        service.client(cfg).register(job)


def test_docker_payload_is_accepted(cfg: Config):
    client = service.client(cfg)
    spec = service.spec(cfg, "ok").model_copy(update={"gpus": 1, "machine": "nowhere"})
    run_id = translate.run_id("docker-check")
    client.register(translate.to_nomad(spec, run_id, cfg.jobs, {"Name": "nvidia/gpu", "Count": 1}))
    assert service.run(cfg, run_id).state == "waiting"
    service.cancel(cfg, run_id)


def test_machines(cfg: Config):
    machines = service.machines(cfg)
    assert [m.online for m in machines] == [True]
    assert machines[0].cores > 0
    assert machines[0].memory_mb > 0
