from __future__ import annotations

from .. import ops
from .nomad import NomadError
from .service import JobError, NotFound, Run, check_name, check_run_id


def _helper(verb: str, arg: str, interactive: bool) -> dict:
    try:
        return ops.helper(verb, arg, interactive=interactive)
    except ops.OpError as e:
        kind = e.out.get("kind")
        if kind == "nomad":
            raise NomadError(e.out["status"], e.out["message"]) from None
        message = e.out.get("error") or str(e)
        raise (NotFound if kind == "missing" else JobError)(message) from None


def submit(name: str, interactive: bool = True) -> Run:
    check_name(name)
    return Run.model_validate(_helper("job-submit", name, interactive)["run"])


def cancel(run_id: str, interactive: bool = True) -> None:
    check_run_id(run_id)
    _helper("job-cancel", run_id, interactive)


def retry(run_id: str, interactive: bool = True) -> Run:
    check_run_id(run_id)
    return Run.model_validate(_helper("job-retry", run_id, interactive)["run"])
