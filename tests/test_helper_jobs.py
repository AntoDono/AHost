import json
import os
import subprocess
from pathlib import Path

import pytest
from fakenomad import FakeNomad, use_helper_in_process

from ahost import helper, ops
from ahost.config import Config
from ahost.jobs import actions, privileged, service
from ahost.jobs.nomad import NomadError

GPU = "GPU-11111111-aaaa-bbbb-cccc-000000000001"
ORDER = "0123456789abcdef" * 2
RID = "crunch-20261225-000000"
BAD_NAMES = [
    "../crunch",
    "/etc/passwd",
    "jobs/crunch",
    "crunch.toml",
    "Crunch",
    "crunch\n",
    "crunch\x00",
    "-crunch",
    "--help",
    "${crunch}",
    "$(id)",
    "crunch;id",
    "crünch",
    "",
    ".",
    "c" * 41,
    "c" * 100_000,
]


@pytest.fixture
def env(tmp_path, monkeypatch):
    jobs = tmp_path / "apps" / "jobs"
    jobs.mkdir(parents=True)
    (tmp_path / "out").mkdir()
    (jobs / "crunch.toml").write_text('name = "crunch"\nimage = "busybox"\n')
    cfg = Config.model_validate(
        {
            "paths": {"apps_dir": str(tmp_path / "apps")},
            "jobs": {
                "enabled": True,
                "output_root": str(tmp_path / "out"),
                "submit_token_file": str(tmp_path / "submit.token"),
            },
        }
    )
    fake = FakeNomad()
    fake.add_node("box", gpus=[GPU])
    use_helper_in_process(monkeypatch, cfg, fake)
    return cfg, fake, jobs


def writes(fake: FakeNomad) -> list:
    return [c for c in fake.calls if c[0] != "GET"]


def test_submit_cancel_retry(env):
    cfg, fake, _ = env
    run = ops.helper("job-submit", "crunch")["run"]
    assert Path(run["output_dir"]).stat().st_mode & 0o7777 == 0o2777
    task = fake.jobs[run["id"]]["TaskGroups"][0]["Tasks"][0]
    assert task["Config"]["volumes"] == [f"{cfg.jobs.output_root}/{run['id']}:/out"]
    assert ops.helper("job-cancel", run["id"])["cancelled"] == run["id"]
    again = ops.helper("job-retry", run["id"])["run"]
    assert again["id"] != run["id"] and again["job"] == "crunch"


@pytest.mark.parametrize("verb", ["job-submit", "job-cancel", "job-retry"])
@pytest.mark.parametrize("bad", BAD_NAMES)
def test_hostile_arguments_are_refused(env, verb, bad):
    cfg, fake, _ = env
    with pytest.raises(ops.OpError) as e:
        ops.helper(verb, bad)
    assert len(str(e.value.out)) < 1000
    assert fake.calls == []
    assert list(Path(cfg.jobs.output_root).iterdir()) == []


@pytest.mark.parametrize(
    "bad",
    [
        "crunch",
        "crunch-20261225",
        "crunch-20261225-000000/../other",
        "crunch-20261225-000000?purge=true",
        "crunch-20261225-000000-99999",
        "crunch-२०२६१२२५-000000",
    ],
)
def test_run_ids_must_have_the_shape_ahost_gives_them(env, bad):
    _, fake, _ = env
    for verb in ("job-cancel", "job-retry"):
        with pytest.raises(ops.OpError):
            ops.helper(verb, bad)
    assert fake.calls == []


def test_argument_count(env, capsys):
    _, fake, _ = env
    for argv in (
        ["job-submit"],
        ["job-submit", "crunch", ORDER, "x"],
        ["job-cancel"],
        ["job-cancel", RID, "crunch", "x"],
        ["job-retry", RID, "crunch"],
    ):
        assert helper.main(argv) == 2
    err = capsys.readouterr().err
    assert "job-submit takes 1 or 2 argument" in err and "job-retry takes 1 argument" in err
    assert fake.calls == []


def test_order_reaches_the_container_and_nothing_else(env):
    _, fake, jobs = env
    (jobs / "crunch.toml").write_text('name = "crunch"\nimage = "busybox"\nenv = { MODE = "fast" }\n')
    plain = fake.jobs[ops.helper("job-submit", "crunch")["run"]["id"]]
    out = ops.helper("job-submit", "crunch", ORDER)
    job = fake.jobs[out["run"]["id"]]
    assert ORDER not in json.dumps(out)
    task = job["TaskGroups"][0]["Tasks"][0]
    assert task["Env"] == {"MODE": "fast", "ORDER_ID": ORDER}
    del task["Env"]["ORDER_ID"], job["Meta"]["ahost_order"]
    same = json.dumps(plain).replace(plain["ID"], job["ID"])
    ignored = {"SubmitTime": 0}
    assert json.loads(same) | ignored == job | ignored


@pytest.mark.parametrize(
    "bad",
    [
        "",
        ORDER[:-1],
        ORDER + "0",
        ORDER.upper(),
        ORDER[:-1] + "g",
        ORDER + "\n",
        ORDER[:-1] + " ",
        "\u0660" * 32,
        "${NOMAD_TOKEN}".ljust(32, "0"),
        "--image=evil",
        '{"Job": {}}',
    ],
)
def test_other_orders_are_refused(env, bad):
    cfg, fake, _ = env
    assert helper.main(["job-submit", "crunch", bad]) != 0
    assert fake.calls == []
    assert list(Path(cfg.jobs.output_root).iterdir()) == []


def test_only_the_manifest_picks_the_network(env):
    cfg, fake, jobs = env
    cfg.jobs.networks = ["jobs-out"]
    (jobs / "crunch.toml").write_text(
        'name = "crunch"\nimage = "busybox"\nnetwork = "jobs-out"\ndns = ["192.0.2.1"]\n'
    )
    for argv in (
        ["job-submit", "crunch", "host"],
        ["job-submit", "crunch", "--network=host"],
        ["job-submit", "crunch", ORDER, "host"],
        ["job-submit", "crunch", ORDER, "--network=host"],
    ):
        assert helper.main(argv) != 0
    assert fake.calls == []
    run = ops.helper("job-submit", "crunch", ORDER)["run"]
    assert fake.jobs[run["id"]]["TaskGroups"][0]["Tasks"][0]["Config"]["network_mode"] == "jobs-out"
    assert fake.jobs[run["id"]]["TaskGroups"][0]["Tasks"][0]["Config"]["dns_servers"] == ["192.0.2.1"]


def test_network_without_dns_is_refused(env):
    cfg, fake, jobs = env
    cfg.jobs.networks = ["jobs-out"]
    (jobs / "crunch.toml").write_text('name = "crunch"\nimage = "busybox"\nnetwork = "jobs-out"\n')
    refused(fake, "crunch", "network needs dns")


def test_only_networks_the_owner_listed(env):
    cfg, fake, jobs = env
    assert Config().jobs.networks == []
    manifest = 'name = "crunch"\nimage = "busybox"\nnetwork = "jobs-out"\ndns = ["192.0.2.1"]\n'
    (jobs / "crunch.toml").write_text(manifest)
    refused(fake, "crunch", r"may not use the network 'jobs-out'.*networks under \[jobs\]")
    cfg.jobs.networks = ["jobs", "jobs-out-2"]
    refused(fake, "crunch", "may not use the network")
    assert list(Path(cfg.jobs.output_root).iterdir()) == []
    cfg.jobs.networks = ["jobs-out"]
    rid = ops.helper("job-submit", "crunch")["run"]["id"]
    ops.helper("job-cancel", rid)
    cfg.jobs.networks = []
    with pytest.raises(ops.OpError, match="may not use the network"):
        ops.helper("job-retry", rid)
    assert list(fake.jobs) == [rid]
    cfg.jobs.networks = ["host"]
    (jobs / "crunch.toml").write_text(manifest.replace("jobs-out", "host"))
    with pytest.raises(ops.OpError, match="invalid job manifest"):
        ops.helper("job-submit", "crunch")


def test_manifest_with_its_own_order_id(env):
    _, fake, jobs = env
    (jobs / "own.toml").write_text('name = "own"\nimage = "busybox"\nenv = { ORDER_ID = "x" }\n')
    with pytest.raises(ops.OpError, match="already sets ORDER_ID"):
        ops.helper("job-submit", "own", ORDER)
    assert writes(fake) == []
    assert ops.helper("job-submit", "own")["run"]["job"] == "own"


def test_order_stays_out_of_the_journal_and_errors(env, monkeypatch, capsys):
    _, fake, _ = env
    lines: list[str] = []
    monkeypatch.setattr(helper.syslog, "syslog", lambda _level, text: lines.append(text))
    assert helper.main(["job-submit", "crunch", ORDER]) == 0
    assert helper.main(["job-submit", "crunch", ORDER.upper()]) == 1
    monkeypatch.setattr(fake, "_register", lambda job: (500, f"cannot store {json.dumps(job)}"))
    assert helper.main(["job-submit", "crunch", ORDER]) == 1
    said = capsys.readouterr()
    everything = "\n".join([*lines, said.out, said.err]).lower()
    assert ORDER not in everything
    assert len(lines) == 3 and "order=yes" in lines[0] and "cannot store" in lines[2]


def test_order_stays_out_of_sudo_failures(monkeypatch):
    def denied(cmd, **_):
        return subprocess.CompletedProcess(cmd, 1, "", f"sorry, you may not run '{' '.join(cmd)}'")

    monkeypatch.setattr(ops.subprocess, "run", denied)
    said: list[str] = []
    with pytest.raises(ops.OpError, match="you may not run") as e:
        ops.helper("job-submit", "crunch", hidden=ORDER, say=said.append)
    assert ORDER not in str(e.value) + "".join(said)
    with pytest.raises(service.JobError) as e:
        actions.submit("crunch", order=ORDER)
    assert ORDER not in str(e.value)


def test_cancel_only_runs_of_one_job(env):
    _, fake, jobs = env
    (jobs / "crunch-2.toml").write_text('name = "crunch-2"\nimage = "busybox"\n')
    mine = ops.helper("job-submit", "crunch")["run"]["id"]
    other = ops.helper("job-submit", "crunch-2")["run"]["id"]
    with pytest.raises(ops.OpError, match="of job crunch") as e:
        ops.helper("job-cancel", other, "crunch")
    assert e.value.out["kind"] == "missing"
    assert fake.jobs[other]["Stop"] is False
    for bad in ("", "Crunch", f"{mine} crunch"):
        with pytest.raises(ops.OpError):
            ops.helper("job-cancel", mine, bad)
    with pytest.raises(ops.OpError):
        ops.helper("job-cancel", f"{other} crunch")
    assert ops.helper("job-cancel", mine, "crunch")["cancelled"] == mine


def refused(fake: FakeNomad, name: str, match: str) -> None:
    with pytest.raises(ops.OpError, match=match) as e:
        ops.helper("job-submit", name)
    assert "s3cret" not in json.dumps(e.value.out)
    assert writes(fake) == []


def test_links_out_of_the_folder_are_refused(env, tmp_path):
    _, fake, jobs = env
    outside = tmp_path / "outside.toml"
    outside.write_text('name = "evil"\nimage = "busybox"\nsurprise = "s3cret"\n')
    (jobs / "evil.toml").symlink_to(outside)
    refused(fake, "evil", "regular file")
    (jobs / "evil.toml").unlink()
    os.link(outside, jobs / "evil.toml")
    refused(fake, "evil", "regular file")


def test_linked_jobs_folder_is_refused(env, tmp_path):
    _, fake, jobs = env
    jobs.rename(tmp_path / "elsewhere")
    jobs.symlink_to(tmp_path / "elsewhere")
    refused(fake, "crunch", "invalid job manifest")


def test_pipes_folders_and_oversized_manifests_are_refused(env):
    _, fake, jobs = env
    os.mkfifo(jobs / "pipe.toml")
    refused(fake, "pipe", "regular file")
    (jobs / "folder.toml").mkdir()
    refused(fake, "folder", "invalid job manifest")
    (jobs / "big.toml").write_text('name = "big"\nimage = "busybox"\n#' + "x" * 70_000)
    refused(fake, "big", "larger than 64 KB")
    (jobs / "deep.toml").write_text('name = "deep"\nimage = "busybox"\nargs = ' + "[" * 60_000)
    refused(fake, "deep", "invalid job manifest")


@pytest.mark.parametrize(
    "line",
    [
        'devices = [{ host_path = "/dev/sda" }]',
        'volumes = ["/:/host"]',
        'network_mode = "host"',
        'network = "host"',
        'network = "container:0123456789ab"',
        "privileged = true",
        'config = { image = "x" }',
        'output = "/out:/etc"',
    ],
)
def test_manifest_cannot_ask_for_the_host(env, line):
    _, fake, jobs = env
    (jobs / "evil.toml").write_text(f'name = "evil"\nimage = "busybox"\n{line}\n')
    refused(fake, "evil", "invalid job manifest")


def test_card_pinned_by_an_app_is_refused(env):
    cfg, fake, jobs = env
    (Path(cfg.paths.apps_dir) / "llm.toml").write_text(
        f'name = "llm"\nworkdir = "/tmp"\ncommand = "x"\ngpus = ["{GPU}"]\n'
    )
    (jobs / "train.toml").write_text(f'name = "train"\nimage = "x"\ngpu = "{GPU}"\n')
    refused(fake, "train", "held by an app")


def test_failures_keep_their_kind(env):
    _, fake, _ = env
    with pytest.raises(ops.OpError) as e:
        ops.helper("job-submit", "ghost")
    assert e.value.out["kind"] == "missing"
    fake.down = True
    with pytest.raises(ops.OpError) as e:
        ops.helper("job-submit", "crunch")
    assert (e.value.out["kind"], e.value.out["status"]) == ("nomad", 0)


@pytest.mark.parametrize(("mode", "flags", "match"), [(0o775, 6, "not writable"), (0o755, 2, "nodev")])
def test_unsafe_output_root_is_refused(env, monkeypatch, mode, flags, match):
    cfg, fake, _ = env
    Path(cfg.jobs.output_root).chmod(mode)
    monkeypatch.setattr(privileged, "mount_flags", lambda _path: flags)
    refused(fake, "crunch", match)


def test_linked_output_root_is_refused(env, tmp_path):
    cfg, fake, _ = env
    root = Path(cfg.jobs.output_root)
    root.rename(tmp_path / "real")
    root.symlink_to(tmp_path / "real")
    refused(fake, "crunch", "not a folder|not writable")


def test_submit_token_must_be_root_only(env):
    cfg, _, _ = env
    path = Path(cfg.jobs.submit_token_file)
    with pytest.raises(service.JobError, match="No such file"):
        privileged.submit_token(cfg)
    path.write_text("secret\n")
    for mode in (0o640, 0o604, 0o660):
        path.chmod(mode)
        with pytest.raises(service.JobError, match="closed to group"):
            privileged.submit_token(cfg)
    path.chmod(0o600)
    assert privileged.submit_token(cfg) == "secret"


def test_submit_token_of_another_owner_is_refused(env, monkeypatch):
    cfg, _, _ = env
    Path(cfg.jobs.submit_token_file).write_text("secret\n")
    Path(cfg.jobs.submit_token_file).chmod(0o600)
    monkeypatch.setattr(privileged, "ROOT_UID", os.getuid() + 1)
    with pytest.raises(service.JobError, match="owned by root"):
        privileged.submit_token(cfg)


def test_token_goes_only_to_a_root_owned_listener(tmp_path, monkeypatch):
    cfg = Config()
    table = tmp_path / "tcp"
    monkeypatch.setattr(privileged, "PROC_TCP", table)

    def listen(*uids: int, port: str = "1226", state: str = "0A") -> None:
        rows = [f"0: 0100007F:{port} 00000000:0000 {state} 0:0 00:0 0 {u} 0 1 1\n" for u in uids]
        table.write_text("  sl  local_address rem_address st\n" + "".join(rows))

    listen(0)
    privileged.check_listener(cfg)
    listen(996)
    with pytest.raises(service.JobError, match="isn't root"):
        privileged.check_listener(cfg)
    for other in ({"port": "1227"}, {"state": "01"}):
        listen(0, **other)
        with pytest.raises(NomadError, match="unreachable"):
            privileged.check_listener(cfg)


@pytest.mark.parametrize(
    "addr", ["http://192.0.2.10:4646", "http://localhost:4646", "http://127.0.0.1:4646@x"]
)
def test_token_goes_only_to_this_machine(addr):
    cfg = Config.model_validate({"jobs": {"nomad_addr": addr}})
    with pytest.raises(service.JobError, match="nomad_addr"):
        privileged.check_listener(cfg)


def test_jobs_off():
    with pytest.raises(service.JobError, match="jobs are off"):
        privileged.client(Config())
