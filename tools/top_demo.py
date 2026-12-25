import argparse
import math
import random
import sys

from demo_server import GPUS, MACHINES, NOW, RUNS
from rich.console import Console

from ahost.jobs.gpus import Holder
from ahost.jobs.service import Run
from ahost.top.monitor import Frame, GpuView, MachineView, RunView
from ahost.top.view import glyphs_for, render

TICKS = 400


def wave(seed: int, level: float, swing: float) -> list[float | None]:
    rng = random.Random(seed)
    return [
        max(0.0, min(100.0, level + swing * math.sin(i / (9 + seed)) + rng.uniform(-6, 6)))
        for i in range(TICKS)
    ]


def demo_frame() -> Frame:
    levels = {g["uuid"]: g for g in GPUS}
    labels: dict[str, str] = {}
    machines = []
    for n, m in enumerate(MACHINES):
        gpus = []
        for i, g in enumerate(m["gpus"]):
            labels[g["uuid"]] = str(i)
            known = levels.get(g["uuid"], {"util": 93 - 9 * i, "used_mib": 19800 - 5200 * i, "temp": 77 - i})
            online = m["online"]
            if not g["holder"]:
                known = {"util": 0, "used_mib": 12, "temp": 34}
            history = wave(5 * n + i, known["util"], 14) if online and g["holder"] else [0.0] * TICKS * online
            gpus.append(
                GpuView(
                    label=str(i),
                    name=g["name"],
                    util=history[-1] if online else None,
                    used_mib=known["used_mib"] if online else None,
                    total_mib=24576 if online else None,
                    temp=known["temp"] if online else None,
                    healthy=g["healthy"],
                    fresh=online,
                    holder=Holder(**g["holder"]) if g["holder"] else None,
                    history=history,
                )
            )
        cpu = wave(20 + n, 45 + 20 * n, 25) if m["online"] else []
        machines.append(
            MachineView(
                name=m["name"],
                state="online" if m["online"] else "offline",
                note="" if m["online"] else "last reading 09:12:40",
                cpu=cpu[-1] if cpu else None,
                mem_used=int(m["memory_mb"] * 2**20 * (0.44 + 0.2 * n)) if cpu else None,
                mem_total=m["memory_mb"] * 2**20 if cpu else None,
                cpu_history=cpu,
                gpus=gpus,
            )
        )
    runs = [Run(**r) for r in RUNS]
    return Frame(
        now=NOW,
        interval=2,
        ticks=TICKS,
        machines=machines,
        jobs="ok",
        runs=[RunView(r, [labels[u] for u in r.gpus]) for r in runs],
    )


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--width", type=int, default=120)
    p.add_argument("--height", type=int, default=40)
    p.add_argument("--machines", type=int, default=2)
    p.add_argument("--svg")
    a = p.parse_args()
    frame = demo_frame()
    frame.machines = frame.machines[: a.machines]
    color = "truecolor" if a.svg else "auto"
    console = Console(width=a.width, height=a.height, record=bool(a.svg), color_system=color)
    console.print(render(frame, a.width, a.height, glyphs_for(sys.stdout.encoding, "xterm")))
    if a.svg:
        console.save_svg(a.svg, title="ahost top")


if __name__ == "__main__":
    main()
