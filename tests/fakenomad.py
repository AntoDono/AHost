from __future__ import annotations

import contextlib
import copy
import io
import itertools
import json
import os
import re
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from ahost import helper, ops
from ahost.config import Config
from ahost.jobs import privileged, service
from ahost.jobs.nomad import NomadClient, NomadError

_FILTER_RE = re.compile(r'^JobID == "(.*)"$')


def use_helper_in_process(monkeypatch: pytest.MonkeyPatch, cfg: Config, fake: FakeNomad) -> list[tuple]:
    calls: list[tuple] = []

    def run(*args: str, say: Any = None, interactive: bool = True, hidden: str | None = None) -> dict:
        args = (*args, *([hidden] if hidden else []))
        calls.append((*args, interactive))
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = helper.main(list(args))
        out = json.loads(stdout.getvalue().splitlines()[-1])
        if code or not out["ok"]:
            raise ops.OpError(f"ahost-helper {' '.join(args)}: {out['error']}", out)
        return out

    monkeypatch.setattr(ops, "helper", run)
    monkeypatch.setattr(helper, "_cfg", lambda: cfg)
    monkeypatch.setattr(helper.os, "geteuid", lambda: 0)
    monkeypatch.setattr(helper.syslog, "syslog", lambda *_: None)
    monkeypatch.setattr(privileged, "ROOT_UID", os.getuid())
    monkeypatch.setattr(privileged, "mount_flags", lambda _path: 6)
    monkeypatch.setattr(privileged, "client", lambda _cfg: fake.client())
    monkeypatch.setattr(service, "client", lambda _cfg: fake.reader())
    Path(cfg.jobs.output_root).chmod(0o755)
    return calls


class FakeNomad:
    def __init__(self) -> None:
        self.nodes: list[dict] = []
        self.jobs: dict[str, dict] = {}
        self.allocs: dict[str, dict] = {}
        self.logs: dict[tuple[str, str], str] = {}
        self.calls: list[tuple[str, str, dict | None]] = []
        self.stats: dict[str, dict] = {}
        self.down = False
        self._ids = itertools.count(1)
        self._clock = itertools.count(1_798_000_000 * 10**9, 10**9)

    def client(self) -> NomadClient:
        return NomadClient("http://fake:4646", None, transport=self)

    def reader(self) -> NomadClient:
        def send(method: str, path: str, body: dict | None) -> tuple[int, Any]:
            return self(method, path, body) if method == "GET" else (403, "Permission denied")

        return NomadClient("http://fake:4646", None, transport=send)

    def add_node(
        self,
        name: str,
        *,
        gpus: list[str] | tuple[str, ...] = (),
        gpu_name: str = "NVIDIA GeForce RTX 3090",
        status: str = "ready",
        eligible: bool = True,
        cores: int = 16,
        memory_mb: int = 65536,
        address: str = "192.0.2.10",
        unhealthy: tuple[str, ...] = (),
    ) -> dict:
        devices = (
            [
                {
                    "Vendor": "nvidia",
                    "Type": "gpu",
                    "Name": gpu_name,
                    "Instances": [{"ID": u, "Healthy": u not in unhealthy} for u in gpus],
                }
            ]
            if gpus
            else []
        )
        node = {
            "ID": f"node-{next(self._ids)}",
            "Name": name,
            "Address": address,
            "Status": status,
            "SchedulingEligibility": "eligible" if eligible else "ineligible",
            "NodeResources": {
                "Cpu": {"CpuShares": cores * 3000, "TotalCpuCores": cores},
                "Memory": {"MemoryMB": memory_mb},
                "Devices": devices,
            },
        }
        self.nodes.append(node)
        return node

    def set_stats(
        self,
        node: dict,
        *,
        cpu: tuple[float, ...] = (20.0, 40.0),
        mem_used: int = 16 * 2**30,
        mem_total: int = 64 * 2**30,
        disks: tuple[tuple[str, str, int, int], ...] = (("/dev/nvme0n1p2", "/", 400, 1000),),
        gpus: dict[str, tuple[int, int, int, int]] | None = None,
    ) -> None:
        def value(**kw: Any) -> dict:
            return {"Unit": "x", "Desc": "x", **kw}

        instances = {
            uuid: {
                "Summary": None,
                "Timestamp": "2026-12-25T18:00:00Z",
                "Stats": {
                    "Nested": None,
                    "Attributes": {
                        "GPU utilization": value(IntNumeratorVal=util),
                        "Memory state": value(IntNumeratorVal=used, IntDenominatorVal=total),
                        "Temperature": value(IntNumeratorVal=temp),
                        "Power usage": value(IntNumeratorVal=341_000, IntDenominatorVal=350_000),
                    },
                },
            }
            for uuid, (util, used, total, temp) in (gpus or {}).items()
        }
        self.stats[node["ID"]] = {
            "Memory": {
                "Total": mem_total,
                "Available": mem_total - mem_used,
                "Used": mem_used,
                "Free": mem_total // 8,
            },
            "CPU": [{"CPU": f"cpu{i}", "TotalPercent": v, "Idle": 100 - v} for i, v in enumerate(cpu)],
            "DeviceStats": [
                {
                    "Vendor": "nvidia",
                    "Type": "gpu",
                    "Name": "NVIDIA GeForce RTX 3090",
                    "InstanceStats": instances,
                }
            ]
            if instances
            else None,
            "DiskStats": [
                {"Device": device, "Mountpoint": mount, "Used": used * 2**30, "Size": size * 2**30}
                for device, mount, used, size in disks
            ],
            "Timestamp": 1_798_000_000 * 10**9,
            "Uptime": 1000,
        }

    def place(
        self,
        job_id: str,
        node: str,
        *,
        status: str = "running",
        gpus: list[str] | tuple[str, ...] = (),
        exit_code: int | None = None,
        stdout: str = "",
        stderr: str = "",
    ) -> dict:
        alloc_id = f"alloc-{next(self._ids):04d}-0000-0000-0000-000000000000"
        now = next(self._clock)
        task: dict[str, Any] = {
            "State": "pending" if status == "pending" else "running",
            "Failed": False,
            "StartedAt": None if status == "pending" else "2026-12-25T18:00:00Z",
            "FinishedAt": None,
            "Events": [{"Type": "Received", "ExitCode": 0}],
        }
        alloc = {
            "ID": alloc_id,
            "JobID": job_id,
            "NodeName": node,
            "ClientStatus": status,
            "DesiredStatus": "run",
            "TaskStates": {"run": task},
            "CreateTime": now,
            "ModifyTime": now,
            "AllocatedResources": {
                "Tasks": {
                    "run": {
                        "Devices": [
                            {"Vendor": "nvidia", "Type": "gpu", "Name": "RTX", "DeviceIDs": list(gpus)}
                        ]
                        if gpus
                        else None
                    }
                }
            },
        }
        self.allocs[alloc_id] = alloc
        self.logs[(alloc_id, "stdout")] = stdout
        self.logs[(alloc_id, "stderr")] = stderr
        self.jobs[job_id]["Status"] = "running"
        if exit_code is not None:
            self.finish(alloc_id, exit_code)
        return alloc

    def finish(self, alloc_id: str, exit_code: int, *, rescheduling: bool = False) -> None:
        alloc = self.allocs[alloc_id]
        task = alloc["TaskStates"]["run"]
        task.update(State="dead", Failed=exit_code != 0, FinishedAt="2026-12-25T18:05:00Z")
        task["Events"].append({"Type": "Terminated", "ExitCode": exit_code})
        alloc["ClientStatus"] = "complete" if exit_code == 0 else "failed"
        alloc["ModifyTime"] = next(self._clock)
        self.jobs[alloc["JobID"]]["Status"] = "pending" if rescheduling else "dead"

    def __call__(self, method: str, path: str, body: dict | None) -> tuple[int, Any]:
        self.calls.append((method, path, body))
        if self.down:
            raise NomadError(0, "nomad unreachable at http://fake:4646: connection refused")
        url = urllib.parse.urlsplit(path)
        q = dict(urllib.parse.parse_qsl(url.query))
        parts = url.path.strip("/").split("/")
        route = (method, *parts[:3])
        if route == ("GET", "v1", "nodes"):
            nodes = copy.deepcopy(self.nodes)
            if q.get("resources") != "true":
                for n in nodes:
                    n.pop("NodeResources")
            return 200, nodes
        if route == ("GET", "v1", "jobs"):
            stubs = [{k: v for k, v in j.items() if k != "TaskGroups"} for j in self.jobs.values()]
            if q.get("meta") != "true":
                for s in stubs:
                    s.pop("Meta", None)
            return 200, copy.deepcopy(stubs)
        if route == ("POST", "v1", "jobs"):
            return self._register((body or {})["Job"])
        if route[:3] in (("GET", "v1", "job"), ("DELETE", "v1", "job")) and len(parts) == 3:
            job = self.jobs.get(urllib.parse.unquote(parts[2]))
            if job is None:
                return 404, "job not found"
            if method == "DELETE":
                return self._stop(job)
            return 200, copy.deepcopy(job)
        if route == ("GET", "v1", "allocations"):
            m = _FILTER_RE.match(q.get("filter", ""))
            out = [a for a in self.allocs.values() if not m or a["JobID"] == m.group(1)]
            out = copy.deepcopy(out)
            if q.get("resources") != "true":
                for a in out:
                    a["AllocatedResources"] = None
            return 200, out
        if method == "GET" and parts == ["v1", "client", "stats"]:
            if q.get("node_id") not in self.stats:
                return 404, "No path to node"
            return 200, copy.deepcopy(self.stats[q["node_id"]])
        if route[:3] == ("GET", "v1", "client") and parts[2:4] == ["fs", "logs"] and len(parts) == 5:
            if parts[4] not in self.allocs:
                return 404, "unknown allocation"
            return 200, self.logs.get((parts[4], q.get("type", "stdout")), "")
        return 404, f"fake nomad: no route {method} {path}"

    def _register(self, job: dict) -> tuple[int, Any]:
        for field in ("ID", "Type", "Datacenters", "TaskGroups"):
            if field not in job:
                return 400, f"missing {field}"
        stored = copy.deepcopy(job)
        stored.update(Status="pending", Stop=False, SubmitTime=next(self._clock))
        self.jobs[job["ID"]] = stored
        return 200, {"EvalID": f"eval-{next(self._ids)}", "EvalCreateIndex": 1, "JobModifyIndex": 1}

    def _stop(self, job: dict) -> tuple[int, Any]:
        job.update(Stop=True, Status="dead")
        for a in self.allocs.values():
            if a["JobID"] == job["ID"] and a["ClientStatus"] in ("pending", "running"):
                a.update(ClientStatus="complete", DesiredStatus="stop", ModifyTime=next(self._clock))
                a["TaskStates"]["run"].update(State="dead", FinishedAt="2026-12-25T18:06:00Z")
        return 200, {"EvalID": f"eval-{next(self._ids)}"}
