from pathlib import Path

import pytest
from fakenomad import FakeNomad

from ahost.config import Config
from ahost.jobs import service
from ahost.jobs.gpus import NoFreeGpu, app_pins, device_request, free_cards
from ahost.jobs.manifest import JobSpec
from ahost.jobs.nomad import Node, NodeGpu
from ahost.models import App

A, B, C, D = (f"GPU-{n}0000000-0000-0000-0000-000000000000" for n in "abcd")


def node(name: str, *cards: str, model: str = "RTX 3090", sick: tuple[str, ...] = ()) -> Node:
    gpus = [NodeGpu(uuid=u, name=model, healthy=u not in sick) for u in cards]
    return Node(
        id=name, name=name, address="", online=True, eligible=True, cores=8, memory_mb=1024, gpus=gpus
    )


def spec(**kw) -> JobSpec:
    return JobSpec(name="train", image="x", **kw)


def allowed(request: dict) -> list[str]:
    (constraint,) = request["Constraints"]
    assert constraint["LTarget"] == "${device.ids}"
    assert constraint["Operand"] == "set_contains_any"
    return constraint["RTarget"].split(",")


NODES = [node("box", A, B), node("tower", C)]
FREE = free_cards(NODES, {A: "llm"})


def test_app_pins_cover_every_process(tmp_path):
    app = App.model_validate(
        {
            "name": "llm",
            "workdir": str(tmp_path),
            "processes": {"web": {"command": "x", "gpus": [A]}, "worker": {"command": "y", "gpus": [B]}},
        }
    )
    other = App.model_validate({"name": "blog", "workdir": str(tmp_path), "command": "z"})
    assert app_pins({"llm": app, "blog": other}) == {A: "llm", B: "llm"}


def test_no_gpu_no_device():
    assert device_request(spec(), FREE) is None


def test_pinned_card_is_never_requested():
    request = device_request(spec(gpus=1), FREE)
    assert (request["Name"], request["Count"]) == ("nvidia/gpu", 1)
    assert allowed(request) == [B, C]


def test_unhealthy_card_is_never_requested():
    assert allowed(device_request(spec(gpus=1), free_cards([node("tower", B, C, sick=(C,))], {}))) == [B]


def test_machine_limits_the_cards():
    assert allowed(device_request(spec(gpus=1, machine="tower"), FREE)) == [C]


def test_named_card():
    request = device_request(spec(gpu=C), FREE)
    assert (request["Count"], allowed(request)) == (1, [C])
    with pytest.raises(NoFreeGpu, match=A):
        device_request(spec(gpu=A), FREE)
    with pytest.raises(NoFreeGpu, match=C):
        device_request(spec(gpu=C, machine="box"), FREE)


def test_two_cards_must_share_a_machine_and_a_model():
    with pytest.raises(NoFreeGpu, match="2 GPU"):
        device_request(spec(gpus=2), FREE)
    mixed = node("box", A, model="RTX 3060")
    mixed.gpus += node("box", B, D).gpus
    assert allowed(device_request(spec(gpus=2), free_cards([mixed, node("tower", C)], {}))) == [B, D]
    with pytest.raises(NoFreeGpu):
        device_request(spec(gpus=2), free_cards([mixed], {B: "llm"}))


@pytest.fixture
def env(tmp_path):
    apps = tmp_path / "apps"
    (apps / "jobs").mkdir(parents=True)
    (apps / "llm.toml").write_text(f'name = "llm"\nworkdir = "{tmp_path}"\ncommand = "x"\ngpus = ["{A}"]\n')
    (apps / "jobs" / "train.toml").write_text('name = "train"\nimage = "x"\ngpus = 1\n')
    (apps / "jobs" / "crunch.toml").write_text('name = "crunch"\nimage = "x"\n')
    (apps / "jobs" / "greedy.toml").write_text(f'name = "greedy"\nimage = "x"\ngpu = "{A}"\n')
    cfg = Config.model_validate(
        {"paths": {"apps_dir": str(apps)}, "jobs": {"enabled": True, "output_root": str(tmp_path)}}
    )
    fake = FakeNomad()
    fake.add_node("box", gpus=[A, B])
    fake.add_node("tower", gpus=[C])
    return cfg, fake, fake.client()


def test_submit_and_retry_exclude_app_cards(env):
    cfg, fake, c = env
    first = service.submit(cfg, "train", c)
    fake.place(first.id, "tower", gpus=[C], exit_code=1)
    for run in (first, service.retry(cfg, first.id, c)):
        (device,) = fake.jobs[run.id]["TaskGroups"][0]["Tasks"][0]["Resources"]["Devices"]
        assert allowed(device) == [B, C]


def test_submit_refuses_an_app_card(env):
    cfg, fake, c = env
    with pytest.raises(service.JobError, match="held by an app"):
        service.submit(cfg, "greedy", c)
    assert fake.jobs == {}


def test_unpinned_apps_and_observed_units_hold_the_cards_they_use(env, monkeypatch):
    cfg, fake, c = env
    cfg = cfg.model_copy(update={"observe": cfg.observe.model_copy(update={"units": ["ollama.service"]})})
    app_unit = App.model_validate({"name": "chat", "workdir": "/srv/chat", "command": "x"}).unit("main")
    (Path(cfg.paths.apps_dir) / "chat.toml").write_text(
        'name = "chat"\nworkdir = "/srv/chat"\ncommand = "x"\n'
    )
    use = [(B, app_unit, 900), (C, "docker-abc.scope", 900)]
    monkeypatch.setattr(service, "compute_units", lambda: use)
    run = service.submit(cfg, "train", c)
    (device,) = fake.jobs[run.id]["TaskGroups"][0]["Tasks"][0]["Resources"]["Devices"]
    assert allowed(device) == [C]
    assert service.machines(cfg, c)[0].gpus[1].holder == {"kind": "app", "name": "chat"}
    use.append((C, "ollama.service", 300))
    with pytest.raises(service.JobError, match="no app holds"):
        service.submit(cfg, "train", c)


def test_broken_app_manifest_blocks_gpu_jobs_only(env, tmp_path):
    cfg, _, c = env
    (tmp_path / "apps" / "broken.toml").write_text("name = ")
    with pytest.raises(service.JobError, match="broken"):
        service.submit(cfg, "train", c)
    assert service.submit(cfg, "crunch", c).state == "waiting"


def test_machines_show_who_holds_each_card(env):
    cfg, fake, c = env
    run = service.submit(cfg, "train", c)
    alloc = fake.place(run.id, "tower", gpus=[C])

    def held() -> dict[str, dict | None]:
        return {g.uuid: g.holder for m in service.machines(cfg, c) for g in m.gpus}

    assert held() == {A: {"kind": "app", "name": "llm"}, B: None, C: {"kind": "job", "name": run.id}}
    fake.finish(alloc["ID"], 0)
    assert held()[C] is None
