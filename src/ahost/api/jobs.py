from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from ..config import Config
from ..jobs import actions, metrics, service
from ..jobs.manifest import load_jobs
from ..jobs.nomad import NomadError

METRICS_BUDGET_S = 0.4


class Submit(BaseModel):
    name: str


def _nomad_failure(e: NomadError) -> HTTPException:
    if e.status == 0:
        return HTTPException(503, "Nomad is not reachable. Check that its service is running.")
    if e.status == 403:
        return HTTPException(503, "Nomad refused AHost's access token. Check the token files under [jobs].")
    if e.status >= 500:
        return HTTPException(503, f"Nomad answered with error {e.status}. Check its service log.")
    if e.status == 404:
        return HTTPException(404, "Nomad no longer has the data of this run.")
    return HTTPException(502, f"Nomad rejected the request: {e.message[:300]}")


def register(app: FastAPI, cfg: Config) -> None:
    async def call(fn: Callable[..., Any], *args: Any) -> Any:
        try:
            return await run_in_threadpool(fn, *args)
        except NomadError as e:
            raise _nomad_failure(e) from None
        except service.NotFound as e:
            raise HTTPException(404, str(e)) from None
        except service.JobError as e:
            raise HTTPException(409, str(e)) from None

    def writable() -> None:
        if not cfg.jobs.enabled:
            raise HTTPException(409, "Jobs are off on this server. Set enabled = true under [jobs].")

    def readable(run_id: str) -> None:
        if not cfg.jobs.enabled:
            raise HTTPException(404, f"no run {run_id}")

    @app.get("/api/machines")
    async def machines():
        return {"machines": await call(service.machines, cfg) if cfg.jobs.enabled else []}

    @app.get("/api/jobs")
    async def jobs():
        if not cfg.jobs.enabled:
            return {"runs": [], "specs": [], "invalid": {}, "enabled": False}
        runs = await call(service.queue, cfg)
        specs, invalid = await run_in_threadpool(load_jobs, cfg.paths.apps_dir)
        return {"runs": runs, "specs": sorted(specs), "invalid": invalid, "enabled": True}

    @app.post("/api/jobs")
    async def submit(body: Submit):
        writable()
        return await call(actions.submit, body.name, False)

    events = metrics.Reader(cfg.jobs.events_file)

    @app.get("/api/job-metrics")
    async def job_metrics():
        return await run_in_threadpool(events.read, METRICS_BUDGET_S)

    @app.get("/api/jobs/{run_id}")
    async def run(run_id: str):
        readable(run_id)
        return await call(service.run, cfg, run_id)

    @app.get("/api/jobs/{run_id}/logs")
    async def logs(run_id: str, kind: Literal["stdout", "stderr"] = "stdout"):
        readable(run_id)
        return {"text": await call(service.logs, cfg, run_id, kind)}

    @app.post("/api/jobs/{run_id}/cancel")
    async def cancel(run_id: str):
        writable()
        await call(actions.cancel, run_id, False)
        return {"ok": True}

    @app.post("/api/jobs/{run_id}/retry")
    async def retry(run_id: str):
        writable()
        return await call(actions.retry, run_id, False)
