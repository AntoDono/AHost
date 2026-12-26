from __future__ import annotations

from datetime import UTC, datetime

from ..config import Jobs
from .manifest import JobSpec

TASK = "run"
CONTAINER_USER = "0:0"
CAP_DROP = ["mknod", "setuid", "setgid"]
ORDER_ENV = "ORDER_ID"
ORDER_META = "ahost_order"
DAY_NS = 24 * 3600 * 10**9
SECOND_NS = 10**9


def run_id(name: str, now: datetime | None = None) -> str:
    return f"{name}-{(now or datetime.now(UTC)).strftime('%Y%m%d-%H%M%S')}"


def output_dir(cfg_jobs: Jobs, rid: str) -> str:
    return f"{cfg_jobs.output_root.rstrip('/')}/{rid}"


def to_nomad(spec: JobSpec, rid: str, cfg_jobs: Jobs, device: dict | None, order: str | None = None) -> dict:
    docker: dict = {
        "image": spec.image,
        "volumes": [f"{output_dir(cfg_jobs, rid)}:{spec.output}"],
        "cap_drop": CAP_DROP,
        "security_opt": ["no-new-privileges"],
    }
    if spec.command:
        docker["command"] = spec.command
    if spec.args:
        docker["args"] = list(spec.args)
    if spec.network:
        docker["network_mode"] = spec.network
    if spec.dns:
        docker["dns_servers"] = list(spec.dns)
    resources: dict = {"Cores": spec.cores, "MemoryMB": spec.memory_mb}
    if device is not None:
        resources["Devices"] = [device]
        docker["runtime"] = "nvidia"
    job: dict = {
        "ID": rid,
        "Name": rid,
        "Type": "batch",
        "Datacenters": [cfg_jobs.datacenter],
        "Priority": spec.priority,
        "Meta": {"ahost": "job", "ahost_job": spec.name},
        "TaskGroups": [
            {
                "Name": TASK,
                "Count": 1,
                "RestartPolicy": {"Attempts": 0, "Mode": "fail", "Interval": DAY_NS, "Delay": 15 * SECOND_NS},
                "ReschedulePolicy": {
                    "Attempts": spec.retries,
                    "Interval": DAY_NS,
                    "Delay": 5 * SECOND_NS,
                    "DelayFunction": "constant",
                    "Unlimited": False,
                },
                "Tasks": [
                    {
                        "Name": TASK,
                        "Driver": "docker",
                        "User": CONTAINER_USER,
                        "Config": docker,
                        "Env": dict(spec.env),
                        "Resources": resources,
                    }
                ],
            }
        ],
    }
    if order is not None:
        job["Meta"][ORDER_META] = "yes"
        job["TaskGroups"][0]["Tasks"][0]["Env"][ORDER_ENV] = order
    if spec.machine:
        job["Constraints"] = [{"LTarget": "${node.unique.name}", "RTarget": spec.machine, "Operand": "="}]
    return job
