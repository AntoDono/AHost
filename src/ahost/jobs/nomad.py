from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel

LOG_TAIL_BYTES = 1024 * 1024

Transport = Callable[[str, str, dict | None], tuple[int, Any]]


class NomadError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"nomad {status}: {message}" if status else message)
        self.status = status
        self.message = message


class NodeGpu(BaseModel):
    uuid: str
    name: str
    healthy: bool


class Node(BaseModel):
    id: str
    name: str
    address: str
    online: bool
    eligible: bool
    cores: int
    memory_mb: int
    gpus: list[NodeGpu]


class GpuStats(BaseModel):
    uuid: str
    name: str
    util: float | None = None
    used_mib: float | None = None
    total_mib: float | None = None
    temp: float | None = None
    power: float | None = None
    power_limit: float | None = None


class Disk(BaseModel):
    mount: str
    used: int
    total: int


class HostStats(BaseModel):
    cores: list[float]
    mem_total: int
    mem_available: int
    mem_cached: int
    disks: list[Disk] = []
    gpus: list[GpuStats] = []
    uptime: int | None = None
    load: tuple[float, float, float] | None = None
    swap_used: int | None = None
    swap_total: int | None = None
    disk_read: float | None = None
    disk_write: float | None = None
    net_down: float | None = None
    net_up: float | None = None

    @property
    def cpu_percent(self) -> float | None:
        return sum(self.cores) / len(self.cores) if self.cores else None


class Alloc(BaseModel):
    id: str
    job_id: str
    node_name: str
    client_status: str
    desired_status: str
    task_states: dict[str, Any]
    created: int
    modified: int
    exit_code: int | None
    gpus: list[str]


def _http_transport(addr: str, token: str | None, timeout: float) -> Transport:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def send(method: str, path: str, body: dict | None) -> tuple[int, Any]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(addr.rstrip("/") + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("X-Nomad-Token", token)
        try:
            with opener.open(req, timeout=timeout) as resp:
                status, raw, ctype = resp.status, resp.read(), resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            status, raw, ctype = e.code, e.read(), e.headers.get("Content-Type", "")
        except (urllib.error.URLError, OSError) as e:
            raise NomadError(0, f"nomad unreachable at {addr}: {getattr(e, 'reason', e)}") from None
        text = raw.decode(errors="replace")
        if "json" in ctype and text:
            return status, json.loads(text)
        return status, text

    return send


def _exit_code(task_states: dict[str, Any]) -> int | None:
    code = None
    for st in task_states.values():
        for ev in st.get("Events") or []:
            if ev.get("Type") == "Terminated":
                code = ev.get("ExitCode")
    return code


def _alloc_gpus(alloc: dict) -> list[str]:
    tasks = (alloc.get("AllocatedResources") or {}).get("Tasks") or {}
    return [
        i
        for t in tasks.values()
        for d in t.get("Devices") or []
        if d.get("Vendor") == "nvidia" and d.get("Type") == "gpu"
        for i in d.get("DeviceIDs") or []
    ]


def _node(n: dict) -> Node:
    res = n.get("NodeResources") or {}
    gpus = [
        NodeGpu(uuid=i["ID"], name=d.get("Name", ""), healthy=bool(i.get("Healthy")))
        for d in res.get("Devices") or []
        if d.get("Vendor") == "nvidia" and d.get("Type") == "gpu"
        for i in d.get("Instances") or []
    ]
    return Node(
        id=n["ID"],
        name=n["Name"],
        address=n.get("Address", ""),
        online=n.get("Status") == "ready",
        eligible=n.get("SchedulingEligibility") == "eligible",
        cores=int((res.get("Cpu") or {}).get("TotalCpuCores") or 0),
        memory_mb=int((res.get("Memory") or {}).get("MemoryMB") or 0),
        gpus=gpus,
    )


def _watts(milliwatts: int | None) -> float | None:
    return None if milliwatts is None else milliwatts / 1000


def _gpu_stats(uuid: str, name: str, stats: dict) -> GpuStats:
    attrs = (stats.get("Stats") or {}).get("Attributes") or {}
    util, temp, memory, power = (
        attrs.get(k) or {} for k in ("GPU utilization", "Temperature", "Memory state", "Power usage")
    )
    return GpuStats(
        uuid=uuid,
        name=name,
        util=util.get("IntNumeratorVal"),
        temp=temp.get("IntNumeratorVal"),
        used_mib=memory.get("IntNumeratorVal"),
        total_mib=memory.get("IntDenominatorVal"),
        power=_watts(power.get("IntNumeratorVal")),
        power_limit=_watts(power.get("IntDenominatorVal")),
    )


def unique_disks(found: list[tuple[str, Disk]]) -> list[Disk]:
    by_device: dict[str, Disk] = {}
    for device, disk in sorted(found, key=lambda f: len(f[1].mount)):
        if disk.total and not device.startswith("/dev/loop"):
            by_device.setdefault(device, disk)
    return sorted(by_device.values(), key=lambda d: (d.mount != "/", -d.total))


def _host_stats(data: dict) -> HostStats:
    mem = data.get("Memory") or {}
    total, used, free = (int(mem.get(k) or 0) for k in ("Total", "Used", "Free"))
    disks = [
        (d.get("Device", ""), Disk(mount=d.get("Mountpoint", ""), used=d["Used"], total=d["Size"]))
        for d in data.get("DiskStats") or []
    ]
    return HostStats(
        cores=[min(100.0, float(c.get("TotalPercent") or 0)) for c in data.get("CPU") or []],
        mem_total=total,
        mem_available=int(mem.get("Available") or 0),
        mem_cached=max(0, total - used - free),
        disks=unique_disks(disks),
        uptime=data.get("Uptime"),
        gpus=[
            _gpu_stats(uuid, d.get("Name", ""), stats or {})
            for d in data.get("DeviceStats") or []
            if d.get("Vendor") == "nvidia" and d.get("Type") == "gpu"
            for uuid, stats in (d.get("InstanceStats") or {}).items()
        ],
    )


class NomadClient:
    def __init__(
        self, addr: str, token: str | None, transport: Transport | None = None, timeout: float = 10.0
    ) -> None:
        self.addr = addr
        self._send = transport or _http_transport(addr, token, timeout)

    def _call(self, method: str, path: str, body: dict | None = None) -> Any:
        status, data = self._send(method, path, body)
        if status >= 400:
            raise NomadError(status, data if isinstance(data, str) else json.dumps(data))
        return data

    def nodes(self) -> list[Node]:
        return [_node(n) for n in self._call("GET", "/v1/nodes?resources=true")]

    def host_stats(self, node_id: str) -> HostStats:
        data = self._call("GET", "/v1/client/stats?" + urllib.parse.urlencode({"node_id": node_id}))
        if not isinstance(data, dict):
            raise NomadError(0, "this machine has no readings yet")
        return _host_stats(data)

    def jobs(self) -> list[dict]:
        return [
            j for j in self._call("GET", "/v1/jobs?meta=true") if (j.get("Meta") or {}).get("ahost") == "job"
        ]

    def job(self, job_id: str) -> dict:
        return self._call("GET", f"/v1/job/{urllib.parse.quote(job_id, safe='')}")

    def allocations(self, job_id: str | None = None) -> list[Alloc]:
        q = {"resources": "true"}
        if job_id is not None:
            q["filter"] = f"JobID == {json.dumps(job_id)}"
        return [
            Alloc(
                id=a["ID"],
                job_id=a["JobID"],
                node_name=a.get("NodeName", ""),
                client_status=a.get("ClientStatus", ""),
                desired_status=a.get("DesiredStatus", ""),
                task_states=a.get("TaskStates") or {},
                created=int(a.get("CreateTime") or 0),
                modified=int(a.get("ModifyTime") or 0),
                exit_code=_exit_code(a.get("TaskStates") or {}),
                gpus=_alloc_gpus(a),
            )
            for a in self._call("GET", "/v1/allocations?" + urllib.parse.urlencode(q))
        ]

    def register(self, job: dict) -> str:
        return self._call("POST", "/v1/jobs", {"Job": job, "EnforceIndex": True, "JobModifyIndex": 0})[
            "EvalID"
        ]

    def stop(self, job_id: str) -> None:
        self._call("DELETE", f"/v1/job/{urllib.parse.quote(job_id, safe='')}")

    def logs(self, alloc_id: str, task: str, kind: Literal["stdout", "stderr"]) -> str:
        q = urllib.parse.urlencode(
            {"task": task, "type": kind, "plain": "true", "origin": "end", "offset": LOG_TAIL_BYTES}
        )
        data = self._call("GET", f"/v1/client/fs/logs/{alloc_id}?{q}")
        return data if isinstance(data, str) else json.dumps(data)
