from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from ..api.system import cpu_percent
from ..jobs.nomad import Disk, HostStats, unique_disks

SECTOR = 512


@dataclass
class Counters:
    at: float
    disk_read: int
    disk_write: int
    net_down: int
    net_up: int


def parse_diskstats(text: str, names: set[str]) -> tuple[int, int]:
    rows = [f for f in map(str.split, text.splitlines()) if len(f) > 9 and f[2] in names]
    return sum(int(f[5]) for f in rows) * SECTOR, sum(int(f[9]) for f in rows) * SECTOR


def parse_netdev(text: str, hardware: set[str]) -> tuple[int, int]:
    counts = {}
    for line in text.splitlines():
        name, colon, rest = line.partition(":")
        if colon:
            fields = rest.split()
            counts[name.strip()] = int(fields[0]), int(fields[8])
    chosen = hardware & counts.keys() or counts.keys() - {"lo"}
    return sum(counts[n][0] for n in chosen), sum(counts[n][1] for n in chosen)


def parse_mounts(text: str) -> list[tuple[str, str]]:
    def plain(field: str) -> str:
        return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), field)

    rows = [line.split() for line in text.splitlines()]
    return [
        (plain(f[0]), plain(f[1])) for f in rows if len(f) > 2 and (f[0].startswith("/dev/") or f[2] == "zfs")
    ]


def parse_meminfo(text: str) -> dict[str, int]:
    rows = (line.partition(":") for line in text.splitlines())
    return {k: int(v.split()[0]) * 1024 for k, _, v in rows if v.split()}


def hardware_interfaces(root: Path = Path("/sys/class/net")) -> set[str]:
    return {p.parent.name for p in root.glob("*/device")}


def _disk(mount: str) -> Disk | None:
    try:
        s = os.statvfs(mount)
    except OSError:
        return None
    return Disk(mount=mount, used=(s.f_blocks - s.f_bfree) * s.f_frsize, total=s.f_blocks * s.f_frsize)


class LocalReader:
    def __init__(self) -> None:
        self._last: Counters | None = None

    def _count(self, devices: set[str]) -> Counters:
        read, write = parse_diskstats(Path("/proc/diskstats").read_text(), devices)
        down, up = parse_netdev(Path("/proc/net/dev").read_text(), hardware_interfaces())
        return Counters(time.monotonic(), read, write, down, up)

    def __call__(self) -> HostStats:
        mounts = parse_mounts(Path("/proc/self/mounts").read_text())
        found = [(device, disk) for device, mount in mounts if (disk := _disk(mount))]
        devices = {Path(os.path.realpath(d)).name for d, _ in found if not d.startswith("/dev/loop")}
        before = self._last or self._count(devices)
        cores = cpu_percent()
        now = self._last = self._count(devices)
        mem = parse_meminfo(Path("/proc/meminfo").read_text())

        def rate(field: str) -> float:
            seconds = max(0.001, now.at - before.at)
            return max(0, getattr(now, field) - getattr(before, field)) / seconds

        return HostStats(
            cores=cores,
            mem_total=mem["MemTotal"],
            mem_available=mem["MemAvailable"],
            mem_cached=mem.get("Buffers", 0) + mem.get("Cached", 0) + mem.get("SReclaimable", 0),
            swap_total=mem.get("SwapTotal"),
            swap_used=mem.get("SwapTotal", 0) - mem.get("SwapFree", 0),
            disks=unique_disks(found),
            uptime=int(float(Path("/proc/uptime").read_text().split()[0])),
            load=os.getloadavg(),
            disk_read=rate("disk_read"),
            disk_write=rate("disk_write"),
            net_down=rate("net_down"),
            net_up=rate("net_up"),
        )
