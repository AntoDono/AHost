from __future__ import annotations

import math
import random
import time

from ahost.api.live import INTERVAL, WINDOW, Feed, HeldGpu
from ahost.config import Config
from ahost.jobs.gpus import Holder
from ahost.jobs.nomad import Disk, HostStats, Node
from ahost.jobs.service import Run
from ahost.top.monitor import Frame, MachineView, RunView

GB = 2**30


def wave(t: float, seed: int, level: float, swing: float, top: float = 100.0) -> float:
    slow, mid, fast = 41 + seed * 7 % 23, 13 + seed * 5 % 9, 3 + seed % 4
    v = math.sin(t / slow + seed) + 0.45 * math.sin(t / mid + 2 * seed) + 0.2 * math.sin(t / fast)
    noise = random.Random(int(t) * 31 + seed).uniform(-0.25, 0.25)
    return min(top, max(0.0, level + swing * (v + noise)))


def burst(t: float, seed: int, period: float, share: float) -> float:
    phase = (t / period + seed * 0.37) % 1
    return 1.0 if phase < share else 0.0


def cores(t: float, seed: int, count: int, level: float) -> list[float]:
    rng = random.Random(seed)
    shared = level / 3 * (wave(t, seed, 50, 30) / 50 - 1)
    return [
        min(100.0, max(0.0, wave(t, seed + i, level * rng.uniform(0.2, 1.9), level / 4) + shared))
        for i in range(count)
    ]


def card(label: int, name: str, total: int, values: tuple[float, float, float, float], limit: int, holder):
    util, used, temp, power = values
    return HeldGpu(
        label=str(label),
        name=name,
        util=round(util),
        used_mib=used * 1024,
        total_mib=total,
        temp=round(temp),
        power=power,
        power_limit=limit,
        healthy=True,
        fresh=True,
        in_use=holder is not None,
        history=[],
        holder=holder,
    )


class DemoReadings:
    def __init__(self, cfg: Config, runs: list[dict], quiet: bool = False) -> None:
        self.cfg = cfg
        self.runs = runs
        self.quiet = quiet
        self.at: float | None = None

    def poll(self) -> None:
        return

    def nodes(self) -> list[Node]:
        return [
            Node(
                id=name,
                name=name,
                address=address,
                online=online,
                eligible=online,
                cores=16,
                memory_mb=65536,
                gpus=[],
            )
            for name, address, online in (
                ("alpha", "192.0.2.10", True),
                ("beta", "192.0.2.20", True),
                ("gamma", "192.0.2.30", False),
            )
        ]

    def _alpha(self, t: float) -> MachineView:
        busy = 0.03 if self.quiet else 1.0
        chat: Holder = {"kind": "app", "name": "chat-ui"}
        whisper: Holder = {"kind": "app", "name": "whisper"}
        job: Holder = {"kind": "job", "name": "nightly-eval-20261225-113000"}
        step = 1.0 if burst(t, 3, 47, 0.8) else 0.35
        whisper_use = 82 * burst(t, 1, 71, 0.4) * busy
        gpus = [
            card(0, "RTX 4090", 24564, (wave(t, 2, 68, 14) * busy, 17.4, 62, 40 + 290 * busy), 450, chat),
            card(1, "RTX 4090", 24564, (whisper_use, 9.2, 51, 60 + 2 * whisper_use), 450, whisper),
            card(
                2,
                "RTX 3090",
                24576,
                (wave(t, 5, 93, 4) * step * busy, 21.8, 40 + 38 * busy, 40 + 290 * step * busy),
                350,
                job,
            ),
            card(3, "RTX 3090", 24576, (0, 0.3, 34, 22), 350, None),
        ]
        cpu = cores(t, 11, 32, 34 * busy)
        return MachineView(
            name="alpha",
            state="online",
            stats=HostStats(
                cores=cpu,
                mem_total=128 * GB,
                mem_available=int(128 * GB - wave(t, 4, 57, 3) * GB),
                mem_cached=38 * GB,
                swap_total=16 * GB,
                swap_used=1 * GB,
                disks=[
                    Disk(mount="/", used=612 * GB, total=931 * GB),
                    Disk(mount="/data", used=5300 * GB, total=7452 * GB),
                    Disk(mount="/models", used=1490 * GB, total=1863 * GB),
                ],
                uptime=int(86400 * 41 + t % 86400),
                load=(14.2 * busy, 12.9 * busy, 11.0 * busy),
                disk_read=wave(t, 9, 120e6, 80e6, 1e9) * busy,
                disk_write=wave(t, 8, 30e6, 20e6, 1e9) * busy,
                net_down=wave(t, 6, 38e6, 22e6, 1e9) * busy,
                net_up=(wave(t, 7, 9e6, 5e6, 1e9) + 24e6 * burst(t, 2, 90, 0.2)) * busy,
            ),
            gpus=gpus,
        )

    def _beta(self, t: float) -> MachineView:
        job: Holder = {"kind": "job", "name": "train-lora-20261225-101500"}
        busy = 0.02 if self.quiet else 1.0
        use = wave(t, 8, 86, 7) * busy
        return MachineView(
            name="beta",
            state="online",
            stats=HostStats(
                cores=cores(t, 23, 16, 48 * busy),
                mem_total=64 * GB,
                mem_available=int(64 * GB - wave(t, 3, 41, 2) * GB),
                mem_cached=12 * GB,
                disks=[
                    Disk(mount="/", used=388 * GB, total=1863 * GB),
                    Disk(mount="/scratch", used=856 * GB, total=931 * GB),
                ],
                uptime=int(86400 * 3 + t % 86400),
            ),
            gpus=[card(0, "RTX 3060", 12288, (use, 10.3, 36 + 35 * busy, 14 + 144 * busy), 170, job)],
        )

    def tick(self) -> Frame:
        t = self.at or time.time()
        gamma = MachineView(name="gamma", state="offline", note="last reading 09:12:40")
        machines = [self._alpha(t), self._beta(t), gamma]
        labels = {"GPU-demo-2": "2", "GPU-demo-t0": "0"}
        return Frame(
            now=t,
            interval=INTERVAL,
            ticks=1,
            machines=machines,
            jobs="ok",
            runs=[RunView(Run(**r), [labels.get(u, "0") for u in r["gpus"]]) for r in self.runs],
        )


def fill(feed: Feed, readings: DemoReadings) -> None:
    now = time.time()
    for back in range(WINDOW + 20, 0, -1):
        readings.at = now - back
        feed.sample()
    readings.at = None
