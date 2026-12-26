from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from rich.text import Text

from .theme import Ramp

Block = list[Text]
WINDOW = 300
VISIBLE = 0.005


@dataclass(frozen=True)
class Glyphs:
    corners: str
    levels: str
    below: str
    on: str
    off: str
    cut: str


BLOCKS = Glyphs("╭╮╰╯─│", "▁▂▃▄▅▆▇█", " ▔▀▀▀▀██", "━", "─", "…")
CONSOLE = Glyphs("┌┐└┘─│", "─█", " █", "=", "─", "~")
ASCII = Glyphs("++++-|", "_#", " #", "=", "-", "~")


def glyphs_for(encoding: str, term: str) -> Glyphs:
    if not encoding.lower().replace("-", "").startswith("utf"):
        return ASCII
    return CONSOLE if term == "linux" else BLOCKS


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
        line = Text.assemble((start + h, color))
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
    full = 0 if share is None or share < VISIBLE else max(1, round(share * width))
    full = max(0, min(width, full))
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


def _height(share: float, levels: str, rows: int = 1) -> int:
    share = min(1.0, share)
    if len(levels) == 2:
        return 2 * round(share * rows) or 1
    if share < VISIBLE:
        return 1
    steps = len(levels) * rows
    return min(steps, 1 + max(1, round(share * (steps - 1))))


def level(share: float, g: Glyphs) -> str:
    return g.levels[_height(share, g.levels) - 1]


def graph(
    history: list[float | None],
    width: int,
    rows: int,
    ramp: Ramp,
    g: Glyphs,
    interval: float,
    ticks: int,
    top: float = 100.0,
    below: bool = False,
) -> Block:
    if width < 1 or rows < 1:
        return []
    levels = g.below if below else g.levels
    steps = len(levels)
    cells = buckets(history, width, interval, ticks)
    heights = [_height((v or 0.0) / top, levels, rows) for v in cells]
    marks = " " + levels
    plot = [
        "".join(marks[min(steps, max(0, h - row * steps))] for h in heights) for row in reversed(range(rows))
    ]
    lines = [Text(row, ramp.at((rows - i - 0.5) / rows)) for i, row in enumerate(plot)]
    return lines[::-1] if below else lines
