from __future__ import annotations

import os
import re
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from ..config import Config
from ..gpu import compute_units
from ..manifest_io import load_all
from ..models import NAME_RE, App
from .gpus import Holder, NoFreeGpu, app_pins, cards_in_use, device_request, free_cards, holders
from .manifest import JobSpec, load_job
from .nomad import Alloc, NomadClient, NomadError
from .translate import ORDER_ENV, ORDER_META, TASK, output_dir, run_id, to_nomad

State = Literal["waiting", "running", "done", "failed", "cancelled"]
RUN_ID_RE = re.compile(r"[a-z][a-z0-9-]{0,39}-[0-9]{8}-[0-9]{6}(-[0-9]{1,4})?")
ORDER_RE = re.compile(r"[0-9a-f]{32}")
FINISHED: tuple[State, ...] = ("done", "failed", "cancelled")


class JobError(Exception):
    pass


class NotFound(JobError):
    pass


class Run(BaseModel):
    id: str
    job: str
    state: State
    priority: int
    machine: str | None
    gpus: list[str]
    submitted: str
    started: str | None
    finished: str | None
    exit_code: int | None
    output_dir: str


class MachineGpu(BaseModel):
    uuid: str
    name: str
    healthy: bool
    holder: Holder | None = None


class Machine(BaseModel):
    name: str
    address: str
    online: bool
    eligible: bool
    ahost: bool
    cores: int
    memory_mb: int
    gpus: list[MachineGpu]


def token(cfg: Config) -> str | None:
    env = os.environ.get("NOMAD_TOKEN")
    if env:
        return env
    try:
        return Path(cfg.jobs.token_file).read_text().strip() or None
    except OSError:
        return None


def client(cfg: Config) -> NomadClient:
    return NomadClient(cfg.jobs.nomad_addr, token(cfg))


def ahost_node(cfg: Config) -> str:
    return cfg.jobs.ahost_node or socket.gethostname()


def _iso_ns(ns: int | None) -> str | None:
    if not ns:
        return None
    return datetime.fromtimestamp(ns / 1e9, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _iso(ts: str | None) -> str | None:
    if not ts or ts.startswith("0001-"):
        return None
    return (
        datetime.fromisoformat(ts.replace("Z", "+00:00"))
        .astimezone(UTC)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def state_of(job: dict, alloc: Alloc | None) -> State:
    status = alloc.client_status if alloc else None
    if status == "complete" and alloc is not None and alloc.desired_status != "stop":
        return "done"
    if job.get("Stop") or (alloc is not None and alloc.desired_status == "stop"):
        return "cancelled"
    if status in ("pending", "running"):
        return "running"
    if status in ("failed", "lost") and job.get("Status") == "dead":
        return "failed"
    return "waiting"


def to_run(cfg: Config, job: dict, allocs: list[Alloc]) -> Run:
    alloc = max(allocs, key=lambda a: a.created) if allocs else None
    st = state_of(job, alloc)
    task = (alloc.task_states.get(TASK) or {}) if alloc else {}
    finished = _iso(task.get("FinishedAt")) if st in FINISHED else None
    if st == "cancelled" and finished is None and alloc is not None:
        finished = _iso_ns(alloc.modified)
    return Run(
        id=job["ID"],
        job=(job.get("Meta") or {}).get("ahost_job", ""),
        state=st,
        priority=int(job.get("Priority", 50)),
        machine=alloc.node_name if alloc else None,
        gpus=alloc.gpus if alloc else [],
        submitted=_iso_ns(job.get("SubmitTime")) or "",
        started=_iso(task.get("StartedAt")),
        finished=finished,
        exit_code=alloc.exit_code if alloc and st in ("done", "failed") else None,
        output_dir=output_dir(cfg.jobs, job["ID"]),
    )


def check_name(name: str) -> None:
    if not NAME_RE.fullmatch(name):
        raise NotFound(f"no job manifest {name[:80]!r}: names must match {NAME_RE.pattern}")


def check_run_id(rid: str) -> None:
    if not RUN_ID_RE.fullmatch(rid):
        raise NotFound(f"no run {rid[:80]!r}")


def check_order(order: str) -> None:
    if not ORDER_RE.fullmatch(order):
        raise JobError("an order must be exactly 32 lowercase hex characters")


def _order_of(job: dict) -> str | None:
    if ORDER_META not in (job.get("Meta") or {}):
        return None
    return job["TaskGroups"][0]["Tasks"][0]["Env"][ORDER_ENV]


def spec(cfg: Config, name: str) -> JobSpec:
    check_name(name)
    try:
        return load_job(cfg.paths.apps_dir, name)
    except FileNotFoundError:
        raise NotFound(f"no job manifest {Path(cfg.paths.apps_dir) / 'jobs' / f'{name}.toml'}") from None
    except (ValueError, OSError) as e:
        raise JobError(f"{name}: invalid job manifest: {e}") from None


def app_cards(cfg: Config, apps: dict[str, App]) -> dict[str, str]:
    return cards_in_use(apps, cfg.observe.units, compute_units()) | app_pins(apps)


def device_for(cfg: Config, c: NomadClient, sp: JobSpec) -> dict | None:
    if not sp.gpu_count:
        return None
    apps, errors = load_all(Path(cfg.paths.apps_dir))
    if errors:
        raise JobError(f"cannot tell which GPUs are taken: fix app manifest(s) {', '.join(errors)} first")
    try:
        return device_request(sp, free_cards(c.nodes(), app_cards(cfg, apps)))
    except NoFreeGpu as e:
        raise JobError(str(e)) from None


def _job(c: NomadClient, rid: str) -> dict:
    try:
        job = c.job(rid)
    except NomadError as e:
        if e.status == 404:
            raise NotFound(f"no run {rid}") from None
        raise
    if (job.get("Meta") or {}).get("ahost") != "job":
        raise NotFound(f"no run {rid}")
    return job


def _free_id(c: NomadClient, name: str) -> str:
    base = run_id(name)
    taken = {j["ID"] for j in c.jobs()}
    rid, n = base, 1
    while rid in taken:
        n += 1
        rid = f"{base}-{n}"
    return rid


def _submit(cfg: Config, c: NomadClient, sp: JobSpec, order: str | None = None) -> Run:
    if sp.network is not None and sp.network not in cfg.jobs.networks:
        raise JobError(
            f"{sp.name}: jobs may not use the network {sp.network!r}; "
            "the owner has to add it to networks under [jobs] in the AHost config"
        )
    rid = _free_id(c, sp.name)
    job = to_nomad(sp, rid, cfg.jobs, device_for(cfg, c, sp), order)
    out = Path(output_dir(cfg.jobs, rid))
    try:
        out.mkdir()
        out.chmod(0o2777)
    except OSError as e:
        raise JobError(f"cannot create the output folder {out}: {e.strerror}") from None
    try:
        c.register(job)
    except NomadError:
        out.rmdir()
        raise
    return run(cfg, rid, c)


def submit(cfg: Config, name: str, c: NomadClient, order: str | None = None) -> Run:
    if order is not None:
        check_order(order)
    sp = spec(cfg, name)
    if order is not None and ORDER_ENV in sp.env:
        raise JobError(f"{name}: the manifest already sets {ORDER_ENV}, so it can't be given an order")
    return _submit(cfg, c, sp, order)


def queue(cfg: Config, c: NomadClient | None = None) -> list[Run]:
    c = c or client(cfg)
    by_job: dict[str, list[Alloc]] = {}
    for a in c.allocations():
        by_job.setdefault(a.job_id, []).append(a)
    runs = [to_run(cfg, j, by_job.get(j["ID"], [])) for j in c.jobs()]
    return sorted(runs, key=lambda r: r.submitted, reverse=True)


def run(cfg: Config, rid: str, c: NomadClient | None = None) -> Run:
    c = c or client(cfg)
    return to_run(cfg, _job(c, rid), c.allocations(rid))


def logs(
    cfg: Config, rid: str, kind: Literal["stdout", "stderr"] = "stdout", c: NomadClient | None = None
) -> str:
    c = c or client(cfg)
    order = _order_of(_job(c, rid))
    allocs = c.allocations(rid)
    if not allocs:
        return ""
    text = c.logs(max(allocs, key=lambda a: a.created).id, TASK, kind)
    return text.replace(order, "<order>") if order else text


def cancel(cfg: Config, rid: str, c: NomadClient, job: str | None = None) -> None:
    check_run_id(rid)
    if job is not None:
        check_name(job)
    r = run(cfg, rid, c)
    if job is not None and r.job != job:
        raise NotFound(f"no run {rid} of job {job}")
    if r.state in FINISHED:
        raise JobError(f"{rid} is already {r.state}")
    c.stop(rid)


def retry(cfg: Config, rid: str, c: NomadClient) -> Run:
    check_run_id(rid)
    job = _job(c, rid)
    r = to_run(cfg, job, c.allocations(rid))
    if _order_of(job) is not None:
        raise JobError(f"{rid} had an order, which works once; submit {r.job} again with a new order")
    if r.state not in FINISHED:
        raise JobError(f"{rid} is still {r.state}; cancel it first")
    return _submit(cfg, c, spec(cfg, r.job))


def machines(cfg: Config, c: NomadClient | None = None) -> list[Machine]:
    c = c or client(cfg)
    me = ahost_node(cfg)
    nodes = c.nodes()
    apps, _ = load_all(Path(cfg.paths.apps_dir))
    held = holders(nodes, app_cards(cfg, apps), queue(cfg, c))
    return [
        Machine(
            name=n.name,
            address=n.address,
            online=n.online,
            eligible=n.eligible,
            ahost=n.name == me,
            cores=n.cores,
            memory_mb=n.memory_mb,
            gpus=[
                MachineGpu(uuid=g.uuid, name=g.name, healthy=g.healthy, holder=held.get(g.uuid))
                for g in n.gpus
            ],
        )
        for n in sorted(nodes, key=lambda n: n.name)
    ]
