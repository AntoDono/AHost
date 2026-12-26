import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fakenomad import FakeNomad, use_helper_in_process
from pydantic import ValidationError
from typer.testing import CliRunner

from ahost.cli import app
from ahost.config import Config, Jobs
from ahost.jobs import nomad, service
from ahost.jobs.manifest import JobSpec, load_jobs
from ahost.jobs.nomad import NomadClient, NomadError
from ahost.jobs.translate import run_id, to_nomad

GPU_A = "GPU-11111111-aaaa-bbbb-cccc-000000000001"
GPU_B = "GPU-11111111-aaaa-bbbb-cccc-000000000002"


def _cfg(tmp_path: Path) -> Config:
    (tmp_path / "apps" / "jobs").mkdir(parents=True, exist_ok=True)
    return Config.model_validate(
        {
            "paths": {"apps_dir": str(tmp_path / "apps")},
            "jobs": {"enabled": True, "ahost_node": "box", "output_root": str(tmp_path)},
        }
    )


def _write(tmp_path: Path, name: str, body: str) -> None:
    (tmp_path / "apps" / "jobs" / f"{name}.toml").write_text(
        f'name = "{name}"\nimage = "busybox:1.36"\n{body}'
    )


def test_manifest_defaults_and_memory():
    s = JobSpec(name="train", image="busybox")
    assert (s.cores, s.memory_mb, s.gpus, s.priority, s.output, s.retries) == (1, 2048, 0, 50, "/out", 0)
    assert JobSpec(name="a", image="x", memory="512m").memory_mb == 512
    assert JobSpec(name="a", image="x", memory="300").memory_mb == 300
    assert JobSpec(name="a", image="x", memory="1500k").memory_mb == 2
    assert JobSpec(name="a", image="x", gpu=GPU_A).gpu_count == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "Bad"},
        {"memory": "lots"},
        {"memory": "0g"},
        {"priority": 0},
        {"priority": 101},
        {"cores": 0},
        {"gpus": -1},
        {"gpu": "card0"},
        {"gpu": GPU_A, "gpus": 2},
        {"output": "out"},
        {"output": "/a/../etc"},
        {"env": {"1X": "y"}},
        {"image": ""},
        {"image": "a b"},
        {"image": "${attr.unique.hostname}"},
        {"name": "ok\n"},
        {"output": "/"},
        {"output": "/out:rshared"},
        {"output": "/out${NOMAD_META_X}"},
        {"output": "/out\n"},
        {"machine": "${node.unique.name}"},
        {"devices": [{"host_path": "/dev/sda"}]},
        {"volumes": ["/:/host"]},
        {"mounts": []},
        {"network_mode": "host"},
        {"network": "host", "dns": ["192.0.2.1"]},
        {"network": "none", "dns": ["192.0.2.1"]},
        {"network": "bridge", "dns": ["192.0.2.1"]},
        {"network": "default", "dns": ["192.0.2.1"]},
        {"network": "container:0123456789ab", "dns": ["192.0.2.1"]},
        {"network": "container:web", "dns": ["192.0.2.1"]},
        {"network": "Jobs", "dns": ["192.0.2.1"]},
        {"network": "jobs\n", "dns": ["192.0.2.1"]},
        {"network": "jobs_net", "dns": ["192.0.2.1"]},
        {"network": "1jobs", "dns": ["192.0.2.1"]},
        {"network": "a" * 32, "dns": ["192.0.2.1"]},
        {"network": "${node.unique.name}", "dns": ["192.0.2.1"]},
        {"network": "jobs-out"},
        {"network": "jobs-out", "dns": []},
        {"network": "", "dns": ["192.0.2.1"]},
        {"privileged": True},
        {"cap_add": ["sys_admin"]},
        {"runtime": "runc"},
        {"user": "996"},
        {"retries": 11},
        {"surprise": 1},
    ],
)
def test_manifest_rejects(bad):
    with pytest.raises(ValidationError):
        JobSpec.model_validate({"name": "ok", "image": "busybox"} | bad)


def test_load_jobs_reports_broken_files(tmp_path):
    _cfg(tmp_path)
    _write(tmp_path, "good", "")
    _write(tmp_path, "worse", 'gpus = 2\ngpu = "' + GPU_A + '"\n')
    (tmp_path / "apps/jobs/renamed.toml").write_text('name = "other"\nimage = "x"\n')
    (tmp_path / "apps/jobs/broken.toml").write_text("name = ")
    (tmp_path / "apps/jobs/_draft.toml").write_text("junk")
    specs, errors = load_jobs(tmp_path / "apps")
    assert list(specs) == ["good"]
    assert sorted(errors) == ["broken", "renamed", "worse"]


def test_load_jobs_without_folder(tmp_path):
    assert load_jobs(tmp_path) == ({}, {})


def test_translate_cpu_job():
    spec = JobSpec(
        name="train",
        image="busybox:1.36",
        command="sh",
        args=["-c", "echo hi"],
        env={"A": "1"},
        cores=4,
        memory="8g",
        priority=70,
        output="/results",
        machine="tower",
        retries=2,
    )
    j = to_nomad(spec, "train-20261225-130000", Jobs(), None)
    assert (j["ID"], j["Type"], j["Datacenters"], j["Priority"]) == (
        "train-20261225-130000",
        "batch",
        ["home"],
        70,
    )
    assert j["Meta"] == {"ahost": "job", "ahost_job": "train"}
    assert j["Constraints"] == [{"LTarget": "${node.unique.name}", "RTarget": "tower", "Operand": "="}]
    [group] = j["TaskGroups"]
    assert group["RestartPolicy"]["Attempts"] == 0 and group["RestartPolicy"]["Mode"] == "fail"
    assert group["ReschedulePolicy"]["Attempts"] == 2 and group["ReschedulePolicy"]["Unlimited"] is False
    [task] = group["Tasks"]
    assert (task["Name"], task["Driver"], task["Env"]) == ("run", "docker", {"A": "1"})
    assert task["Config"] == {
        "image": "busybox:1.36",
        "command": "sh",
        "args": ["-c", "echo hi"],
        "volumes": ["/srv/ahost-jobs/train-20261225-130000:/results"],
        "cap_drop": ["mknod", "setuid", "setgid"],
        "security_opt": ["no-new-privileges"],
    }
    assert task["User"] == "0:0"
    assert task["Resources"] == {"Cores": 4, "MemoryMB": 8192}


def test_translate_network_and_dns():
    def docker(**fields) -> dict:
        job = to_nomad(JobSpec(name="a", image="x", **fields), "a-20261225-130000", Jobs(), None)
        return job["TaskGroups"][0]["Tasks"][0]["Config"]

    plain = docker()
    assert not {"network_mode", "dns_servers"} & plain.keys()
    dns = ["192.0.2.1", "2001:db8::1"]
    assert docker(dns=dns) == plain | {"dns_servers": dns}
    assert docker(network="jobs-out", dns=dns) == plain | {"network_mode": "jobs-out", "dns_servers": dns}


@pytest.mark.parametrize(
    "server",
    [
        "127.0.0.1",
        "127.0.0.53",
        "127.0.0.11",
        "::1",
        "::ffff:127.0.0.1",
        "::ffff:192.0.2.1",
        "169.254.169.254",
        "fe80::1",
        "fe80::1%eth0",
        "2001:db8::1%eth0",
        "224.0.0.251",
        "ff02::fb",
        "0.0.0.0",
        "::",
        "resolver.example.com",
        "192.0.2.1:53",
        "192.0.2.0/24",
        "192.0.2.01",
        "3221225985",
        3221225985,
        " 192.0.2.1",
        "192.0.2.1\n",
        "${attr.unique.network.ip-address}",
        "",
    ],
)
def test_dns_takes_only_plain_addresses(server):
    with pytest.raises(ValidationError, match="dns"):
        JobSpec(name="a", image="x", dns=["192.0.2.1", server])


def test_dns_is_a_short_list():
    assert len(JobSpec(name="a", image="x", dns=["192.0.2.1"] * 3).dns or []) == 3
    for bad in ([], ["192.0.2.1"] * 4, "192.0.2.1"):
        with pytest.raises(ValidationError):
            JobSpec(name="a", image="x", dns=bad)


def test_translate_gpu_job():
    spec = JobSpec(name="train", image="x", gpus=2)
    device = {"Name": "nvidia/gpu", "Count": 2}
    task = to_nomad(spec, "r", Jobs(datacenter="lab", output_root="/data/"), device)["TaskGroups"][0][
        "Tasks"
    ][0]
    assert task["Resources"]["Devices"] == [device]
    assert task["Config"]["runtime"] == "nvidia"
    assert task["Config"]["volumes"] == ["/data/r:/out"]
    assert "Constraints" not in to_nomad(spec, "r", Jobs(), device)


def test_run_id_format():
    assert run_id("train", datetime(2026, 12, 25, 13, 5, 1, tzinfo=UTC)) == "train-20261225-130501"


def test_client_reads_nodes_and_filters_jobs():
    fake = FakeNomad()
    fake.add_node("box", gpus=[GPU_A, GPU_B], unhealthy=(GPU_B,), cores=24, memory_mb=128000)
    fake.add_node("tower", status="down")
    c = fake.client()
    box, tower = c.nodes()
    assert (box.name, box.online, box.eligible, box.cores, box.memory_mb) == ("box", True, True, 24, 128000)
    assert [(g.uuid, g.healthy) for g in box.gpus] == [(GPU_A, True), (GPU_B, False)]
    assert (tower.online, tower.gpus) == (False, [])
    fake.jobs["other"] = {"ID": "other", "Meta": {"team": "x"}}
    assert c.jobs() == []
    with pytest.raises(NomadError) as e:
        c.job("ghost")
    assert e.value.status == 404


def test_client_sends_token_and_reports_unreachable():
    with pytest.raises(NomadError) as e:
        NomadClient("http://127.0.0.1:9", "secret").nodes()
    assert e.value.status == 0 and "unreachable" in str(e.value) and "secret" not in str(e.value)


@pytest.fixture
def env(tmp_path):
    cfg = _cfg(tmp_path)
    _write(tmp_path, "train", "gpus = 1\nretries = 1\n")
    _write(tmp_path, "crunch", "cores = 2\n")
    fake = FakeNomad()
    fake.add_node("box", gpus=[GPU_A])
    fake.add_node("tower", gpus=[GPU_B], address="192.0.2.20")
    return cfg, fake, fake.client()


def test_state_lifecycle(env):
    cfg, fake, c = env
    r = service.submit(cfg, "train", c)
    assert (r.job, r.state, r.machine, r.started, r.exit_code) == ("train", "waiting", None, None, None)
    assert r.output_dir == f"{cfg.jobs.output_root}/{r.id}"
    sent = fake.jobs[r.id]["TaskGroups"][0]["Tasks"][0]["Resources"]["Devices"]
    assert [(d["Name"], d["Count"]) for d in sent] == [("nvidia/gpu", 1)]
    a = fake.place(r.id, "tower", gpus=[GPU_B])
    r = service.run(cfg, r.id, c)
    assert (r.state, r.machine, r.gpus, r.started) == ("running", "tower", [GPU_B], "2026-12-25T18:00:00Z")
    fake.finish(a["ID"], 0)
    r = service.run(cfg, r.id, c)
    assert (r.state, r.exit_code, r.finished) == ("done", 0, "2026-12-25T18:05:00Z")


def test_failed_then_rescheduled_then_failed(env):
    cfg, fake, c = env
    r = service.submit(cfg, "crunch", c)
    a = fake.place(r.id, "box")
    fake.finish(a["ID"], 2, rescheduling=True)
    assert service.run(cfg, r.id, c).state == "waiting"
    b = fake.place(r.id, "tower")
    fake.finish(b["ID"], 3)
    r = service.run(cfg, r.id, c)
    assert (r.state, r.exit_code, r.machine) == ("failed", 3, "tower")


def test_pending_alloc_counts_as_running(env):
    cfg, fake, c = env
    r = service.submit(cfg, "crunch", c)
    fake.place(r.id, "box", status="pending")
    assert service.run(cfg, r.id, c).state == "running"


def test_cancel_and_retry(env):
    cfg, fake, c = env
    r = service.submit(cfg, "crunch", c)
    with pytest.raises(service.JobError, match="still waiting"):
        service.retry(cfg, r.id, c)
    fake.place(r.id, "box")
    service.cancel(cfg, r.id, c)
    r = service.run(cfg, r.id, c)
    assert (r.state, r.finished) == ("cancelled", "2026-12-25T18:06:00Z")
    with pytest.raises(service.JobError, match="already cancelled"):
        service.cancel(cfg, r.id, c)
    again = service.retry(cfg, r.id, c)
    assert again.id != r.id and again.job == "crunch" and again.state == "waiting"
    assert [x.id for x in service.queue(cfg, c)] == [again.id, r.id]


def test_run_with_an_order(env):
    cfg, fake, c = env
    order = "0123456789abcdef" * 2
    r = service.submit(cfg, "crunch", c, order)
    fake.place(r.id, "box", exit_code=1, stdout=f"claiming {order}\n")
    assert service.logs(cfg, r.id, "stdout", c) == "claiming <order>\n"
    assert order not in service.run(cfg, r.id, c).model_dump_json()
    with pytest.raises(service.JobError, match="submit crunch again with a new order"):
        service.retry(cfg, r.id, c)
    assert list(fake.jobs) == [r.id]


def test_cancel_waiting_run(env):
    cfg, _, c = env
    r = service.submit(cfg, "crunch", c)
    service.cancel(cfg, r.id, c)
    assert service.run(cfg, r.id, c).state == "cancelled"


def test_logs(env):
    cfg, fake, c = env
    r = service.submit(cfg, "crunch", c)
    assert service.logs(cfg, r.id, "stdout", c) == ""
    fake.place(r.id, "box", exit_code=0, stdout="hello\n", stderr="warn\n")
    assert service.logs(cfg, r.id, "stdout", c) == "hello\n"
    assert service.logs(cfg, r.id, "stderr", c) == "warn\n"


def test_output_folder_is_writable_for_any_container_user(env):
    cfg, _, c = env
    r = service.submit(cfg, "crunch", c)
    assert Path(r.output_dir).stat().st_mode & 0o777 == 0o777


def test_nothing_is_queued_without_an_output_folder(env, tmp_path):
    cfg, fake, c = env
    jobs = cfg.jobs.model_copy(update={"output_root": str(tmp_path / "missing")})
    with pytest.raises(service.JobError, match="output folder"):
        service.submit(cfg.model_copy(update={"jobs": jobs}), "crunch", c)
    assert fake.jobs == {}


def test_failed_submit_leaves_no_folder(env, tmp_path, monkeypatch):
    cfg, _, c = env

    def refuse(job: dict) -> str:
        raise NomadError(500, "no leader")

    monkeypatch.setattr(c, "register", refuse)
    before = sorted(tmp_path.iterdir())
    with pytest.raises(NomadError):
        service.submit(cfg, "crunch", c)
    assert sorted(tmp_path.iterdir()) == before


def test_unknown_names_and_foreign_jobs(env):
    cfg, fake, c = env
    with pytest.raises(service.JobError, match="no job manifest"):
        service.submit(cfg, "ghost", c)
    with pytest.raises(service.JobError, match="no run"):
        service.run(cfg, "ghost-1", c)
    theirs = "theirs-20261225-000000"
    fake.jobs[theirs] = {"ID": theirs, "Meta": {}, "Status": "running", "Stop": False}
    for change in (service.cancel, service.retry):
        with pytest.raises(service.NotFound, match="no run"):
            change(cfg, theirs, c)
    assert fake.jobs[theirs]["Stop"] is False


def test_machines(env):
    cfg, _, c = env
    box, tower = service.machines(cfg, c)
    assert (box.name, box.ahost, tower.ahost, tower.address) == ("box", True, False, "192.0.2.20")
    assert box.model_dump()["gpus"] == [
        {"uuid": GPU_A, "name": "NVIDIA GeForce RTX 3090", "healthy": True, "holder": None}
    ]


def test_token_from_env_or_file(tmp_path, monkeypatch):
    tok = tmp_path / "nomad.token"
    cfg = Config.model_validate({"jobs": {"token_file": str(tok)}})
    monkeypatch.delenv("NOMAD_TOKEN", raising=False)
    assert service.token(cfg) is None
    tok.write_text("from-file\n")
    assert service.token(cfg) == "from-file"
    monkeypatch.setenv("NOMAD_TOKEN", "from-env")
    assert service.token(cfg) == "from-env"


def test_reading_never_needs_the_write_token(env, tmp_path, monkeypatch):
    cfg, fake, c = env
    rid = service.submit(cfg, "crunch", c).id
    fake.place(rid, "box", exit_code=0, stdout="hello\n")
    read_token = tmp_path / "nomad.token"
    read_token.write_text("read-only\n")
    jobs = cfg.jobs.model_copy(
        update={"token_file": str(read_token), "submit_token_file": str(tmp_path / "missing")}
    )
    cfg = cfg.model_copy(update={"jobs": jobs})
    monkeypatch.delenv("NOMAD_TOKEN", raising=False)
    seen: list[tuple[str, str | None]] = []

    def transport(_addr: str, token: str | None, _timeout: float):
        def send(method: str, path: str, body: dict | None):
            seen.append((method, token))
            return fake(method, path, body)

        return send

    monkeypatch.setattr(nomad, "_http_transport", transport)
    assert [r.id for r in service.queue(cfg)] == [rid]
    assert service.run(cfg, rid).state == "done"
    assert service.logs(cfg, rid) == "hello\n"
    assert len(service.machines(cfg)) == 2
    assert set(seen) == {("GET", "read-only")}


def test_cli(env, tmp_path, monkeypatch):
    cfg, fake, _ = env
    (tmp_path / "ahost.toml").write_text(
        f'[paths]\napps_dir = "{tmp_path}/apps"\n[jobs]\nenabled = true\nahost_node = "box"\n'
        f'output_root = "{tmp_path}"\n'
    )
    monkeypatch.setenv("AHOST_CONFIG", str(tmp_path / "ahost.toml"))
    use_helper_in_process(monkeypatch, cfg, fake)
    run = CliRunner().invoke
    out = run(app, ["job", "submit", "crunch", "--json"])
    assert out.exit_code == 0, out.output
    rid = json.loads(out.stdout)["id"]
    fake.place(rid, "box", exit_code=0, stdout="hello\n")
    assert json.loads(run(app, ["job", "queue", "--json"]).stdout)[0]["state"] == "done"
    assert rid in run(app, ["job", "queue"]).stdout
    assert json.loads(run(app, ["job", "status", rid, "--json"]).stdout)["exit_code"] == 0
    assert run(app, ["job", "logs", rid]).stdout == "hello\n"
    assert run(app, ["job", "cancel", rid]).exit_code == 1
    assert run(app, ["job", "retry", rid]).exit_code == 0
    ms = json.loads(run(app, ["job", "machines", "--json"]).stdout)
    assert [m["name"] for m in ms] == ["box", "tower"] and ms[0]["ahost"]
    assert "192.0.2.20" in run(app, ["job", "machines"]).stdout
    assert run(app, ["job", "submit", "ghost"]).exit_code == 1
    order = "0123456789abcdef" * 2
    out = run(app, ["job", "submit", "crunch", "--order", order, "--json"])
    assert out.exit_code == 0 and order not in out.output
    mine = json.loads(out.stdout)["id"]
    assert run(app, ["job", "submit", "crunch", "--order", "nope"]).exit_code == 1
    assert run(app, ["job", "cancel", mine, "--job", "train"]).exit_code == 1
    assert run(app, ["job", "cancel", mine, "--job", "crunch"]).exit_code == 0
    fake.down = True
    bad = run(app, ["job", "queue"])
    assert bad.exit_code == 1 and "unreachable" in bad.output


def test_cli_refuses_when_jobs_off(tmp_path, monkeypatch):
    (tmp_path / "ahost.toml").write_text("[jobs]\nenabled = false\n")
    monkeypatch.setenv("AHOST_CONFIG", str(tmp_path / "ahost.toml"))
    out = CliRunner().invoke(app, ["job", "queue"])
    assert out.exit_code == 2 and "jobs are off" in out.output
