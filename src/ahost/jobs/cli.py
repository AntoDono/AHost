from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import typer

from ..config import Config, load
from . import actions, service
from .nomad import NomadError

job_app = typer.Typer(
    no_args_is_help=True, help="Batch jobs on the Nomad cluster: queue, run, free the machine."
)

ConfigOpt = Annotated[
    Path | None,
    typer.Option("--config", "-c", help="config file (default $AHOST_CONFIG or /etc/ahost/ahost.toml)"),
]
JsonOpt = Annotated[bool, typer.Option("--json", help="machine-readable output")]
RunArg = Annotated[str, typer.Argument(metavar="RUN", help="run id, e.g. train-20261225-130501")]


def _cfg(path: Path | None) -> Config:
    try:
        cfg = load(path)
    except FileNotFoundError as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(2) from None
    if not cfg.jobs.enabled:
        typer.secho("jobs are off: set [jobs] enabled = true in the AHost config", fg="red", err=True)
        raise typer.Exit(2)
    return cfg


def _do[T](fn: Callable[[], T]) -> T:
    try:
        return fn()
    except (service.JobError, NomadError) as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(1) from None


def _dump(data: Any) -> None:
    typer.echo(json.dumps(data, indent=2))


def _line(r: service.Run) -> str:
    gpus = f" gpus={','.join(r.gpus)}" if r.gpus else ""
    code = f" exit={r.exit_code}" if r.exit_code is not None else ""
    return f"{r.id:<44} {r.state:<9} p{r.priority:<3} {r.machine or '-':<12} {r.submitted}{code}{gpus}"


def _show(r: service.Run, as_json: bool) -> None:
    if as_json:
        _dump(r.model_dump())
        return
    for k, v in r.model_dump().items():
        typer.echo(f"{k:<11} {v if v not in (None, []) else '-'}")


@job_app.command(help="Queue a run of <apps_dir>/jobs/NAME.toml and print its run id (sudo).")
def submit(
    name: Annotated[str, typer.Argument(help="job manifest name")],
    order: Annotated[
        str | None,
        typer.Option("--order", metavar="ID", help="32 lowercase hex characters, passed on as ORDER_ID"),
    ] = None,
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    _cfg(config)
    r = _do(lambda: actions.submit(name, order=order))
    if as_json:
        _dump(r.model_dump())
    else:
        typer.echo(f"{r.id} {r.state}")


@job_app.command(help="Every run, newest first: waiting, running, done, failed, cancelled.")
def queue(config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    cfg = _cfg(config)
    runs = _do(lambda: service.queue(cfg))
    if as_json:
        _dump([r.model_dump() for r in runs])
        return
    for r in runs:
        typer.echo(_line(r))


@job_app.command(help="One run: state, machine, GPUs, times, exit code, output folder.")
def status(run_id: RunArg, config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    cfg = _cfg(config)
    _show(_do(lambda: service.run(cfg, run_id)), as_json)


@job_app.command(help="Print a run's output from its latest attempt.")
def logs(
    run_id: RunArg,
    stderr: Annotated[bool, typer.Option("--stderr", help="show stderr instead of stdout")] = False,
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    cfg = _cfg(config)
    text = _do(lambda: service.logs(cfg, run_id, "stderr" if stderr else "stdout"))
    if as_json:
        _dump({"text": text})
    else:
        typer.echo(text, nl=False)


@job_app.command(help="Stop a waiting or running run (sudo).")
def cancel(
    run_id: RunArg,
    job: Annotated[
        str | None, typer.Option("--job", metavar="NAME", help="refuse unless the run is of this job")
    ] = None,
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    _cfg(config)
    _do(lambda: actions.cancel(run_id, job=job))
    if as_json:
        _dump({"ok": True})
    else:
        typer.echo(f"{run_id} cancelled")


@job_app.command(help="Queue a finished run's job again as a new run (sudo).")
def retry(run_id: RunArg, config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    _cfg(config)
    r = _do(lambda: actions.retry(run_id))
    if as_json:
        _dump(r.model_dump())
    else:
        typer.echo(f"{r.id} {r.state}")


@job_app.command(help="Every Nomad machine: online, cores, memory, GPUs.")
def machines(config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    cfg = _cfg(config)
    ms = _do(lambda: service.machines(cfg))
    if as_json:
        _dump([m.model_dump() for m in ms])
        return
    for m in ms:
        state = "online" if m.online else "offline"
        tag = " (ahost)" if m.ahost else ""
        typer.echo(f"{m.name}{tag:<8} {state:<8} {m.address:<16} {m.cores} cores {m.memory_mb} MB")
        for g in m.gpus:
            holder = f"{g.holder['kind']} {g.holder['name']}" if g.holder else "free"
            typer.echo(f"    {g.uuid} {g.name} {'ok' if g.healthy else 'unhealthy'} {holder}")
