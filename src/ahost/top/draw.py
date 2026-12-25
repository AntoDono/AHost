from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from rich.text import Text

RGB = tuple[int, int, int]
Block = list[Text]
WINDOW = 300


@dataclass(frozen=True)
class Glyphs:
    corners: str
    levels: str
    on: str
    off: str
    cut: str
    braille: bool = False


FULL = Glyphs("╭╮╰╯─│", " ▁▂▃▄▅▆▇█", "■", "·", "…", braille=True)
CONSOLE = Glyphs("┌┐└┘─│", " ▄█", "■", "·", "~")
ASCII = Glyphs("++++-|", " .:#", "#", ".", "~")


def glyphs_for(encoding: str, term: str) -> Glyphs:
    if not encoding.lower().replace("-", "").startswith("utf"):
        return ASCII
    return CONSOLE if term == "linux" else FULL


@dataclass(frozen=True)
class Ramp:
    stops: tuple[RGB, ...]

    def at(self, share: float) -> str:
        x = min(1.0, max(0.0, share)) * (len(self.stops) - 1)
        i = min(int(x), len(self.stops) - 2)
        a, b = self.stops[i], self.stops[i + 1]
        return "#" + "".join(f"{round(p + (q - p) * (x - i)):02x}" for p, q in zip(a, b, strict=True))


CPU = Ramp(((45, 170, 160), (235, 190, 80), (235, 90, 75)))
MEM = Ramp(((80, 130, 235), (185, 125, 245)))
DISK = Ramp(((205, 145, 60), (240, 95, 70)))
GPU = Ramp(((95, 185, 90), (215, 205, 80), (240, 110, 60)))
DOWN = Ramp(((60, 125, 225), (100, 215, 240)))
UP = Ramp(((165, 75, 190), (250, 140, 200)))
TEMP = Ramp(((120, 190, 220), (120, 190, 220), (235, 190, 80), (245, 80, 70)))


def clean(text: str) -> str:
    return "".join(c if c.isprintable() else " " for c in text)


def fit(line: Text, width: int, g: Glyphs) -> Text:
    if line.cell_len > width:
        line.truncate(max(0, width - 1))
        line.append(g.cut[:width])
    line.pad_right(width - line.cell_len)
    return line


def ends(left: Text, right: Text, width: int, g: Glyphs) -> Text:
    if right.cell_len >= width:
        return fit(left, width, g)
    room = width - right.cell_len
    return fit(left, room - 1, g).append(" ").append_text(right)


def box(
    lines: Block,
    width: int,
    height: int,
    g: Glyphs,
    color: str,
    title: Text | None = None,
    right: Text | None = None,
    bottom: Text | None = None,
    bottom_right: Text | None = None,
) -> Block:
    tl, tr, bl, br, h, v = g.corners
    inner = width - 2

    def edge(start: str, end: str, a: Text | None, b: Text | None) -> Text:
        line = Text(start + h, color)
        room = inner - 2
        for part, last in ((a, False), (b, True)):
            if part is None or not part.cell_len or room < 4:
                continue
            if part.cell_len + 2 > room:
                if last:
                    continue
                part = fit(part, room - 2, g)
            if last:
                line.append(h * (room - part.cell_len - 2), color)
            line.append(" ").append_text(part).append(" ")
            room = 0 if last else room - part.cell_len - 2
        return line.append(h * (room + 1), color).append(end, color)

    body = [fit(line, inner, g) for line in lines[: height - 2]]
    body += [Text(" " * inner) for _ in range(height - 2 - len(body))]
    return [
        edge(tl, tr, title, right),
        *(Text.assemble((v, color), line, (v, color)) for line in body),
        edge(bl, br, bottom, bottom_right),
    ]


def beside(blocks: Sequence[Block], gap: int = 0) -> Block:
    return [Text(" " * gap).join(row) for row in zip(*blocks, strict=True)]


def meter(share: float | None, width: int, ramp: Ramp, g: Glyphs, fresh: bool = True) -> Text:
    line = Text()
    full = 0 if share is None else min(width, max(0, round(share * width)))
    for i in range(full):
        line.append(g.on, ramp.at(i / max(1, width - 1)) if fresh else "bright_black")
    return line.append(g.off * (width - full), "bright_black")


def buckets(history: list[float | None], count: int, interval: float, ticks: int) -> list[float | None]:
    span = max(1, math.ceil(WINDOW / interval / count))
    first = ticks - len(history)
    cells: dict[int, list[float]] = {}
    for i, v in enumerate(history):
        if v is not None:
            cells.setdefault((first + i) // span, []).append(v)
    last = max(0, ticks - 1) // span
    return [sum(cells[c]) / len(cells[c]) if c in cells else None for c in range(last - count + 1, last + 1)]


def level(share: float, g: Glyphs) -> str:
    return g.levels[round(min(1.0, max(0.0, share)) * (len(g.levels) - 1))]


def _heights(values: list[float | None], top: float, steps: int) -> list[int | None]:
    return [None if v is None else round(min(1.0, max(0.0, v / top)) * steps) for v in values]


DOTS = ((0x40, 0x04, 0x02, 0x01), (0x80, 0x20, 0x10, 0x08))


def _braille_rows(heights: list[int], rows: int) -> list[str]:
    out = []
    for row in reversed(range(rows)):
        cells = []
        for pair in zip(heights[::2], heights[1::2], strict=True):
            bits = sum(
                DOTS[side][dot] for side, h in enumerate(pair) for dot in range(min(4, max(0, h - row * 4)))
            )
            cells.append(chr(0x2800 + bits) if bits else " ")
        out.append("".join(cells))
    return out


def graph(
    history: list[float | None],
    width: int,
    rows: int,
    ramp: Ramp,
    g: Glyphs,
    interval: float,
    ticks: int,
    top: float = 100.0,
) -> Block:
    if width < 1 or rows < 1:
        return []
    if g.braille:
        heights = _heights(buckets(history, 2 * width, interval, ticks), top, 4 * rows)
        plot = _braille_rows([0 if h is None else max(1, h) for h in heights], rows)
    else:
        steps = len(g.levels) - 1
        heights = _heights(buckets(history, width, interval, ticks), top, steps * rows)
        plot = [
            "".join(" " if h is None else g.levels[min(steps, max(0, h - row * steps))] for h in heights)
            for row in reversed(range(rows))
        ]
        plot[-1] = "".join("_" if h == 0 else c for h, c in zip(heights, plot[-1], strict=True))
    return [Text(row, ramp.at((rows - i - 0.5) / rows)) for i, row in enumerate(plot)]
