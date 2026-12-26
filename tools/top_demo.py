import argparse
import dataclasses
import math
import random
import sys
import time

from rich.console import Console
from rich.terminal_theme import SVG_EXPORT_THEME, TerminalTheme

from ahost.jobs.nomad import Disk, HostStats
from ahost.jobs.service import Run
from ahost.top.cli import COLORS, GLYPHS
from ahost.top.monitor import Frame, GpuView, MachineView, RunView
from ahost.top.theme import theme_for
from ahost.top.view import render

NOW = time.time()
TICKS = 400
GB = 2**30
LINUX_CONSOLE = TerminalTheme(
    (0, 0, 0),
    (170, 170, 170),
    [
        (0, 0, 0),
        (170, 0, 0),
        (0, 170, 0),
        (170, 85, 0),
        (0, 0, 170),
        (170, 0, 170),
        (0, 170, 170),
        (170, 170, 170),
    ],
    [
        (85, 85, 85),
        (255, 85, 85),
        (85, 255, 85),
        (255, 255, 85),
        (85, 85, 255),
        (255, 85, 255),
        (85, 255, 255),
        (255, 255, 255),
    ],
)


def wave(seed: int, level: float, swing: float, top: float = 100.0) -> list[float | None]:
    rng = random.Random(seed)
    slow, fast = rng.uniform(17, 40), rng.uniform(4, 9)
    return [
        max(
            0.0,
            min(
                top, level + swing * (math.sin(i / slow) + 0.4 * math.sin(i / fast) + rng.uniform(-0.3, 0.3))
            ),
        )
        for i in range(TICKS)
    ]


def ending(history: list[float | None], value: float) -> list[float | None]:
    shift = value - (history[-1] or 0)
    return [min(100.0, max(1.0, (v or 0) + shift)) for v in history]


def card(
    index: int, name: str, util: int, used: float, temp: int, power: int, limit: int, in_use: bool = True
):
    history = ending(wave(40 + index, util, 13), util) if util else [0.0] * TICKS
    return GpuView(
        label=str(index),
        name=name,
        util=history[-1],
        used_mib=used * 1024,
        total_mib=24576,
        temp=temp,
        power=power,
        power_limit=limit,
        healthy=True,
        fresh=True,
        in_use=in_use,
        history=history,
    )


def cores(seed: int, count: int, level: float) -> list[float]:
    rng = random.Random(seed)
    return [min(100.0, max(1.0, rng.gauss(level, 27))) for _ in range(count)]


def machines() -> list[MachineView]:
    down, up = wave(5, 38e6, 26e6, 1e9), wave(7, 8e6, 4e6, 1e9)
    return [
        MachineView(
            name="gpu-box",
            state="online",
            stats=HostStats(
                cores=cores(1, 32, 46),
                mem_total=128 * GB,
                mem_available=71 * GB,
                mem_cached=38 * GB,
                swap_total=16 * GB,
                swap_used=1 * GB,
                disks=[
                    Disk(mount="/", used=612 * GB, total=931 * GB),
                    Disk(mount="/data", used=5300 * GB, total=7452 * GB),
                    Disk(mount="/models", used=1490 * GB, total=1863 * GB),
                ],
                uptime=86400 * 41 + 7200 * 3,
                load=(14.21, 12.87, 11.02),
                disk_read=212e6,
                disk_write=38e6,
                net_down=down[-1],
                net_up=up[-1],
            ),
            cpu_history=ending(wave(20, 45, 22), 49),
            down_history=down,
            up_history=up,
            gpus=[
                card(0, "RTX 4090", 74, 17.4, 64, 318, 450),
                card(1, "RTX 4090", 48, 9.2, 55, 221, 450),
                card(2, "RTX 3090", 91, 21.8, 78, 341, 350),
                card(3, "RTX 3090", 0, 0.1, 34, 22, 350, in_use=False),
            ],
        ),
        MachineView(
            name="workstation",
            state="online",
            stats=HostStats(
                cores=cores(2, 16, 62),
                mem_total=64 * GB,
                mem_available=23 * GB,
                mem_cached=12 * GB,
                disks=[
                    Disk(mount="/", used=388 * GB, total=1863 * GB),
                    Disk(mount="/scratch", used=820 * GB, total=931 * GB),
                ],
                uptime=86400 * 3 + 3600 * 5,
            ),
            cpu_history=ending(wave(21, 62, 20), 51),
            gpus=[card(0, "RTX 3090", 86, 14.3, 76, 329, 350)],
        ),
    ]


def quiet(seed: int, peak: float, top: float = 100.0) -> list[float | None]:
    rng = random.Random(seed)
    return [rng.uniform(0, peak) * (1.0 if rng.random() < 0.3 else 0.3) / 100 * top for _ in range(TICKS)]


def idle(samples: int) -> list[MachineView]:
    out = []
    for n, m in enumerate(machines()):
        assert m.stats
        cpu = quiet(60 + n, 3)[-samples:]
        down, up = quiet(70 + n, 3, 2e4)[-samples:], quiet(80 + n, 3, 9e3)[-samples:]
        here = m.stats.net_down is not None
        stats = m.stats.model_copy(
            update={
                "cores": [
                    float(random.Random(90 + n * 40 + i).choice((0, 0, 0, 1, 3))) for i in range(32 >> n)
                ],
                "mem_available": round(m.stats.mem_total * 0.93),
                "load": (0.02, 0.05, 0.08) if here else None,
                "disk_read": 0 if here else None,
                "disk_write": 41e3 if here else None,
                "net_down": down[-1] if here else None,
                "net_up": up[-1] if here else None,
            }
        )
        cards = [
            dataclasses.replace(
                g, util=0, used_mib=300, temp=33 + i, power=14 + i, in_use=i == 0, history=[0.0] * samples
            )
            for i, g in enumerate(m.gpus)
        ]
        out.append(
            dataclasses.replace(
                m,
                stats=stats,
                cpu_history=cpu,
                down_history=down if here else [],
                up_history=up if here else [],
                gpus=cards,
            )
        )
    return out


def ago(seconds: float | None) -> str | None:
    return None if seconds is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - seconds))


def run(name, stamp, state, priority, machine, gpus, submitted, started=None, finished=None, code=None):
    rid = f"{name}-{stamp}"
    return RunView(
        Run(
            id=rid,
            job=name,
            state=state,
            priority=priority,
            machine=machine,
            gpus=gpus,
            submitted=ago(submitted) or "",
            started=ago(started),
            finished=ago(finished),
            exit_code=code,
            output_dir=f"/srv/ahost-jobs/{rid}",
        ),
        gpus,
    )


def runs() -> list[RunView]:
    big, small = "gpu-box", "workstation"
    return [
        run("train-lora", "20261225-101500", "running", 70, big, ["2"], 5400, 5380),
        run("transcribe", "20261225-112000", "running", 50, small, ["0"], 1500, 1460),
        run("embed-corpus", "20261225-113100", "waiting", 40, None, [], 840),
        run("render-thumbs", "20261225-113400", "waiting", 20, None, [], 660),
        *(
            run("caption-batch", f"20261225-1135{i:02}", "waiting", 10, None, [], 600 - 5 * i)
            for i in range(4)
        ),
        run("render-thumbs", "20261225-090000", "done", 20, small, [], 10200, 10180, 9620, 0),
        run("train-lora", "20261225-073000", "failed", 70, big, ["2"], 14400, 14380, 13900, 1),
        run("nightly-eval", "20261225-040000", "done", 50, big, ["3"], 27000, 26990, 24310, 0),
        run("transcribe", "20261224-220000", "cancelled", 50, small, ["0"], 48600, 48500, 47000),
    ]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--width", type=int, default=200)
    p.add_argument("--height", type=int, default=56)
    p.add_argument("--glyphs", choices=GLYPHS, default="braille")
    p.add_argument("--color", choices=COLORS, default="truecolor")
    p.add_argument("--load", choices=("busy", "idle", "start"), default="busy")
    p.add_argument("--gradient", action="store_true")
    p.add_argument("--queue-rows", type=int)
    p.add_argument("--svg")
    a = p.parse_args()
    shown = machines() if a.load == "busy" else idle(TICKS if a.load == "idle" else 1)
    frame = Frame(
        now=NOW,
        interval=2,
        ticks=1 if a.load == "start" else TICKS,
        machines=shown,
        jobs="ok",
        runs=runs() if a.load == "busy" else [],
    )
    color = COLORS[a.color] if a.svg or sys.stdout.isatty() else None
    console = Console(width=a.width, height=a.height, record=bool(a.svg), color_system=color)
    console.print(
        render(frame, a.width, a.height, GLYPHS[a.glyphs], theme_for(color, a.gradient), a.queue_rows)
    )
    if a.svg:
        look = LINUX_CONSOLE if a.color == "16" else SVG_EXPORT_THEME
        console.save_svg(a.svg, title="ahost top", theme=look)


if __name__ == "__main__":
    main()
