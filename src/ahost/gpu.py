from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Gpu:
    index: int
    uuid: str
    name: str
    bus_id: str
    minor: int | None
    memory_total_mib: int


def _norm_bus(bus: str) -> str:
    dom, rest = bus.lower().split(":", 1)
    return f"{int(dom, 16):04x}:{rest}"


def minors_by_bus(proc_dir: Path = Path("/proc/driver/nvidia/gpus")) -> dict[str, int]:
    out: dict[str, int] = {}
    if not proc_dir.exists():
        return out
    for info in proc_dir.glob("*/information"):
        bus = minor = None
        for line in info.read_text().splitlines():
            k, _, v = line.partition(":")
            if k.strip() == "Bus Location":
                bus = _norm_bus(v.strip())
            elif k.strip() == "Device Minor":
                minor = int(v.strip())
        if bus is not None and minor is not None:
            out[bus] = minor
    return out


def inventory() -> list[Gpu]:
    try:
        out = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,uuid,name,pci.bus_id,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout
    except (FileNotFoundError, subprocess.SubprocessError):
        return []
    minors = minors_by_bus()
    gpus = []
    for line in out.strip().splitlines():
        idx, uuid, name, bus, mem = [c.strip() for c in line.split(",")]
        nb = _norm_bus(bus)
        gpus.append(Gpu(int(idx), uuid, name, nb, minors.get(nb), int(float(mem))))
    return gpus


def compute_units() -> list[tuple[str, str, int]]:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,used_memory", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in out.strip().splitlines():
        try:
            uuid, pid, mem = [c.strip() for c in line.split(",")]
            unit = Path(f"/proc/{pid}/cgroup").read_text().strip().rsplit("/", 1)[-1]
            found.append((uuid, unit, int(float(mem)) if mem[:1].isdigit() else 0))
        except (ValueError, OSError):
            continue
    return found


def minor_map(gpus: list[Gpu] | None = None) -> dict[str, int]:
    return {g.uuid: g.minor for g in (gpus if gpus is not None else inventory()) if g.minor is not None}
