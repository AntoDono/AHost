import json
import os
from pathlib import Path

import pytest
from fakenomad import FakeNomad, use_helper_in_process

from ahost import helper, ops
from ahost.config import Config
from ahost.jobs import privileged, service
from ahost.jobs.nomad import NomadError

GPU = "GPU-11111111-aaaa-bbbb-cccc-000000000001"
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


def test_exactly_one_argument(env, capsys):
    _, fake, _ = env
    for args in ([], ["crunch", "crunch"], ["crunch", '{"Job": {}}']):
        assert helper.main(["job-submit", *args]) == 2
    assert "takes 1 argument" in capsys.readouterr().err
    assert fake.calls == []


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
