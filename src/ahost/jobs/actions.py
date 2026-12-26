from __future__ import annotations

from .. import ops
from .nomad import NomadError
from .service import JobError, NotFound, Run, check_name, check_order, check_run_id


def _helper(verb: str, *args: str, interactive: bool, hidden: str | None = None) -> dict:
    try:
        return ops.helper(verb, *args, interactive=interactive, hidden=hidden)
    except ops.OpError as e:
        kind = e.out.get("kind")
        if kind == "nomad":
            raise NomadError(e.out["status"], e.out["message"]) from None
        message = e.out.get("error") or str(e)
        raise (NotFound if kind == "missing" else JobError)(message) from None


def submit(name: str, interactive: bool = True, order: str | None = None) -> Run:
    check_name(name)
    if order is not None:
        check_order(order)
    out = _helper("job-submit", name, interactive=interactive, hidden=order)
    return Run.model_validate(out["run"])


def cancel(run_id: str, interactive: bool = True, job: str | None = None) -> None:
    check_run_id(run_id)
    if job is not None:
        check_name(job)
    _helper("job-cancel", run_id, *([] if job is None else [job]), interactive=interactive)


def retry(run_id: str, interactive: bool = True) -> Run:
    check_run_id(run_id)
    return Run.model_validate(_helper("job-retry", run_id, interactive=interactive)["run"])
