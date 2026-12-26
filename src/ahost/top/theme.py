from __future__ import annotations

from dataclasses import dataclass, replace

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


def solid(color: str) -> Ramp:
    return Ramp((color,))


@dataclass(frozen=True)
class Theme:
    line: str
    frame_title: str
    cpu_title: str
    mem_title: str
    disk_title: str
    net_title: str
    gpu_title: str
    queue_title: str
    cpu: Ramp
    mem: Ramp
    disk: Ramp
    gpu: Ramp
    vram: Ramp
    down: Ramp
    up: Ramp
    warm: str
    hot: str


TRUECOLOR = Theme(
    line="#5a616b",
    frame_title="bold bright_white",
    cpu_title="bold #22a8a0",
    mem_title="bold #4a68e0",
    disk_title="bold #a87a28",
    net_title="bold #d860c8",
    gpu_title="bold #46a046",
    queue_title="bold #d8c040",
    cpu=solid("#22a8a0"),
    mem=solid("#4a68e0"),
    disk=solid("#a87a28"),
    gpu=solid("#46a046"),
    vram=solid("#46a046"),
    down=solid("#4a68e0"),
    up=solid("#a04ab0"),
    warm="#ebbe50",
    hot="#f55046",
)
GRADIENT = replace(
    TRUECOLOR,
    cpu=blend("2dbaae", "ebbe50", "eb5a4b"),
    mem=blend("5082eb", "b97df5"),
    disk=blend("cd913c", "f05f46"),
    gpu=blend("5fc95a", "d7cd50", "f06e3c"),
    vram=blend("5082eb", "b97df5"),
    down=blend("3c7de1", "64d7f0"),
    up=blend("b553d0", "fa8cc8"),
)
COLORS_256 = Theme(
    line="color(240)",
    frame_title="bold bright_white",
    cpu_title="bold color(37)",
    mem_title="bold color(63)",
    disk_title="bold color(172)",
    net_title="bold color(170)",
    gpu_title="bold color(77)",
    queue_title="bold color(185)",
    cpu=solid("color(37)"),
    mem=solid("color(63)"),
    disk=solid("color(136)"),
    gpu=solid("color(34)"),
    vram=solid("color(34)"),
    down=solid("color(63)"),
    up=solid("color(134)"),
    warm="color(221)",
    hot="color(203)",
)
COLORS_16 = Theme(
    line="bright_black",
    frame_title="bold bright_white",
    cpu_title="bold cyan",
    mem_title="bold bright_blue",
    disk_title="yellow",
    net_title="bold magenta",
    gpu_title="bold green",
    queue_title="bold yellow",
    cpu=solid("cyan"),
    mem=solid("bright_blue"),
    disk=solid("yellow"),
    gpu=solid("green"),
    vram=solid("green"),
    down=solid("bright_blue"),
    up=solid("magenta"),
    warm="bright_yellow",
    hot="bright_red",
)


def theme_for(color_system: str | None, gradient: bool = False) -> Theme:
    if gradient and color_system == "truecolor":
        return GRADIENT
    return {"standard": COLORS_16, "256": COLORS_256}.get(color_system or "", TRUECOLOR)
