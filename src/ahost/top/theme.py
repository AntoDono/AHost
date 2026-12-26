from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

SHADES = 32


@dataclass(frozen=True)
class Ramp:
    colors: tuple[str, ...]

    def at(self, share: float) -> str:
        return self.colors[min(len(self.colors) - 1, int(max(0.0, share) * len(self.colors)))]


def blend(*stops: str) -> Ramp:
    points = [bytes.fromhex(s) for s in stops]
    colors = []
    for n in range(SHADES):
        x = n / (SHADES - 1) * (len(points) - 1)
        i = min(int(x), len(points) - 2)
        pairs = zip(points[i], points[i + 1], strict=True)
        colors.append("#" + "".join(f"{round(p + (q - p) * (x - i)):02x}" for p, q in pairs))
    return Ramp(tuple(colors))


def indexed(numbers: Iterable[int]) -> Ramp:
    return Ramp(tuple(f"color({n})" for n in numbers))


@dataclass(frozen=True)
class Theme:
    frame_line: str
    cpu_line: str
    mem_line: str
    disk_line: str
    net_line: str
    gpu_line: str
    queue_line: str
    cpu: Ramp
    mem: Ramp
    disk: Ramp
    gpu: Ramp
    down: Ramp
    up: Ramp
    temp: Ramp


TRUECOLOR = Theme(
    frame_line="#7d4a9e",
    cpu_line="#22a8a0",
    mem_line="#4a68e0",
    disk_line="#a87a28",
    net_line="#d860c8",
    gpu_line="#46a046",
    queue_line="#d8c040",
    cpu=blend("2dbaae", "ebbe50", "eb5a4b"),
    mem=blend("5082eb", "b97df5"),
    disk=blend("cd913c", "f05f46"),
    gpu=blend("5fc95a", "d7cd50", "f06e3c"),
    down=blend("3c7de1", "64d7f0"),
    up=blend("b553d0", "fa8cc8"),
    temp=blend("78bedc", "78bedc", "ebbe50", "f55046"),
)
COLORS_256 = Theme(
    frame_line="color(98)",
    cpu_line="color(37)",
    mem_line="color(63)",
    disk_line="color(172)",
    net_line="color(170)",
    gpu_line="color(77)",
    queue_line="color(185)",
    cpu=indexed((43, 78, 149, 185, 215, 203)),
    mem=indexed((63, 99, 135, 171)),
    disk=indexed((172, 208, 202)),
    gpu=indexed((77, 113, 185, 215, 203)),
    down=indexed((27, 33, 39, 45)),
    up=indexed((127, 163, 170, 206)),
    temp=indexed((81, 81, 221, 203)),
)
COLORS_16 = Theme(
    frame_line="magenta",
    cpu_line="cyan",
    mem_line="bright_blue",
    disk_line="yellow",
    net_line="bright_magenta",
    gpu_line="green",
    queue_line="bright_yellow",
    cpu=Ramp(("bright_cyan", "bright_yellow", "bright_red")),
    mem=Ramp(("bright_blue", "bright_magenta")),
    disk=Ramp(("yellow", "bright_red")),
    gpu=Ramp(("bright_green", "bright_yellow", "bright_red")),
    down=Ramp(("bright_blue", "bright_cyan")),
    up=Ramp(("magenta", "bright_magenta")),
    temp=Ramp(("bright_cyan", "bright_cyan", "bright_yellow", "bright_red")),
)


def theme_for(color_system: str | None) -> Theme:
    return {"standard": COLORS_16, "256": COLORS_256}.get(color_system or "", TRUECOLOR)
