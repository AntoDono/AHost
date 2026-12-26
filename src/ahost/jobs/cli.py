from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import typer

from ..config import Config, load
from . import actions, metrics, service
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


def _load(path: Path | None) -> Config:
    try:
        return load(path)
    except FileNotFoundError as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(2) from None


def _cfg(path: Path | None) -> Config:
    cfg = _load(path)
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


def _time(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    s = round(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02}s"
    return f"{s // 3600}h{s % 3600 // 60:02}m"


def _spread(s: metrics.Spread) -> str:
    return f"{_time(s.median)} / {_time(s.p95)}" if s.count else "-"


def _table(
    title: str, windows: list[metrics.Window], cells: Callable[[metrics.Window], dict[str, str]]
) -> None:
    columns = [cells(w) for w in windows]
    typer.echo(f"\n{title}")
    for label in columns[-1]:
        typer.echo(f"  {label:<28}" + "".join(f"{c.get(label, '-'):>18}" for c in columns))
    if not columns[-1]:
        typer.echo("  none")


@job_app.command("metrics", help="Anonymous counts from [jobs] events_file: queue, wait, run time, failures.")
def job_metrics(config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    cfg = _load(config)
    m = metrics.Reader(cfg.jobs.events_file).read()
    if as_json:
        _dump(m.model_dump())
    if m.state == "off":
        typer.secho("job metrics are off: set [jobs] events_file in the AHost config", fg="red", err=True)
        raise typer.Exit(2)
    if m.report is None:
        why = "doesn't exist yet" if m.state == "missing" else f"can't be read: {m.detail}"
        typer.secho(f"{cfg.jobs.events_file} {why}", fg="red", err=True)
        raise typer.Exit(1)
    if as_json:
        return
    r = m.report
    typer.echo(f"now: {r.waiting} waiting, {r.running} running, {r.silent} without news for over 24 hours")
    typer.echo("\n" + " " * 30 + "".join(f"{name:>18}" for name in r.windows))
    ws = list(r.windows.values())
    _table("Queued", ws, lambda w: {t.job_type: str(t.queued) for t in w.types if t.queued})
    _table("Ran in the browser", ws, lambda w: {t.job_type: str(t.ok + t.failed) for t in w.browser_types})
    _table("Wait, median / 95%", ws, lambda w: {t.job_type: _spread(t.wait) for t in w.types if t.wait.count})
    _table(
        "Run time, median / 95%", ws, lambda w: {t.job_type: _spread(t.run) for t in w.types if t.run.count}
    )
    _table("Failures by code", ws, lambda w: {f.code: str(f.count) for f in w.failures})
    _table(
        "Runs and busy time",
        ws,
        lambda w: {f"{p.machine} {p.card}": f"{p.runs} / {_time(p.busy_seconds)}" for p in w.places},
    )
    typer.echo(f"\n{r.events} events read, {r.skipped} lines skipped")
