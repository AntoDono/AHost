from __future__ import annotations

import math
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from rich import box
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ..jobs.service import FINISHED
from .monitor import Frame, GpuView, MachineView, RunView

WINDOW = 300
MACHINE_WIDTH = 56
GUTTER = 9
SIZES = ((14, 7), (12, 6), (10, 5), (8, 4), (6, 3), (5, 2), (4, 2), (3, 2), (3, 1), (2, 1), (1, 1), (1, 0))
STATE_STYLE = {
    "online": "bold green",
    "offline": "bold red",
    "stale": "bold yellow",
    "running": "bold green",
    "waiting": "bold yellow",
    "done": "default",
    "failed": "bold red",
    "cancelled": "dim",
}


@dataclass(frozen=True)
class Glyphs:
    levels: str
    track: str
    frame: box.Box
    cut: str


FULL = Glyphs(" ▁▂▃▄▅▆▇█", "░", box.SQUARE, "…")
CONSOLE = Glyphs(" ▄█", "░", box.SQUARE, "~")
ASCII = Glyphs(" .:#", "-", box.ASCII, "~")


def glyphs_for(encoding: str, term: str) -> Glyphs:
    if not encoding.lower().replace("-", "").startswith("utf"):
        return ASCII
    return CONSOLE if term == "linux" else FULL


def clean(text: str) -> str:
    return "".join(c if c.isprintable() else " " for c in text)


def cut(text: str, width: int, g: Glyphs) -> str:
    text = clean(text)
    return text if len(text) <= width else text[: max(0, width - 1)] + g.cut[: max(0, width)]


def buckets(history: list[float | None], width: int, interval: float, ticks: int) -> list[float | None]:
    span = max(1, math.ceil(WINDOW / interval / width))
    first = ticks - len(history)
    cells: dict[int, list[float]] = {}
    for i, v in enumerate(history):
        if v is not None:
            cells.setdefault((first + i) // span, []).append(v)
    last = max(0, ticks - 1) // span
    return [sum(cells[c]) / len(cells[c]) if c in cells else None for c in range(last - width + 1, last + 1)]


def graph(values: list[float | None], rows: int, g: Glyphs) -> list[str]:
    top = len(g.levels) - 1
    heights = [
        None if v is None else max(1, round(min(100.0, max(0.0, v)) / 100 * rows * top)) for v in values
    ]
    return [
        "".join(" " if h is None else g.levels[min(top, max(0, h - row * top))] for h in heights)
        for row in reversed(range(rows))
    ]


def bar(share: float, width: int, g: Glyphs) -> tuple[str, str]:
    full = min(width, max(0, round(share * width)))
    return g.levels[-1] * full, g.track * (width - full)


def percent(v: float | None) -> str:
    return " n/a" if v is None else f"{min(100, round(v)):>3}%"


def span(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02}s"
    if s < 86400:
        return f"{s // 3600}h {s % 3600 // 60:02}m"
    return f"{s // 86400}d {s % 86400 // 3600}h"


def _temp_style(temp: float | None) -> str:
    if temp is None or temp < 75:
        return "default"
    return "bold red" if temp >= 85 else "yellow"


def _holder(g: GpuView) -> tuple[str, str]:
    if g.holder:
        return f"{g.holder['kind']} {g.holder['name']}", "bold magenta" if g.holder[
            "kind"
        ] == "app" else "bold"
    return ("free", "green") if g.healthy else ("unhealthy", "bold red")


def _ends(left: Text, right: Text, width: int) -> Text:
    left.truncate(max(0, width - right.cell_len - 1))
    left.pad_right(max(0, width - right.cell_len - left.cell_len))
    return left.append_text(right)


def _gpu(gpu: GpuView, width: int, rows: int, frame: Frame, g: Glyphs) -> list[Text]:
    dim = "" if gpu.fresh else "dim "
    memory = (
        f"{gpu.used_mib / 1024:.1f}/{gpu.total_mib / 1024:.0f} GB"
        if gpu.used_mib is not None and gpu.total_mib
        else "n/a GB"
    )
    temp = "n/a" if gpu.temp is None else f"{gpu.temp:.0f}C"
    right = Text.assemble(
        (f"{temp:>4}", dim + _temp_style(gpu.temp)), "  ", (f"{memory:>10}", dim + "default")
    )
    who, style = _holder(gpu)
    left = Text.assemble((f"GPU {gpu.label}", "bold"), " ")
    if rows:
        room = max(0, width - right.cell_len - 1 - left.cell_len)
        name = cut(gpu.name, room, g)
        left.append(name)
        left.append("  " + cut(who, max(0, room - len(name) - 2), g), style)
        lines = [_ends(left, right, width)]
        plot = graph(buckets(gpu.history, max(1, width - GUTTER), frame.interval, frame.ticks), rows, g)
        for i, row in enumerate(plot):
            label = percent(gpu.util) if i == len(plot) - 1 else ""
            lines.append(Text.assemble((f"{label:>8} ", dim + "bold"), (row, "green")))
        return lines
    left.append(percent(gpu.util), dim + "bold")
    left.append("  " + cut(who, max(0, width - right.cell_len - 3 - left.cell_len), g), style)
    return [_ends(left, right, width)]


def _machine_height(m: MachineView, size: tuple[int, int]) -> int:
    return 3 + size[0] + len(m.gpus) * (1 + size[1])


def _machine(
    m: MachineView, width: int, height: int, size: tuple[int, int], frame: Frame, g: Glyphs
) -> Panel:
    inner = max(1, width - 4)
    dim = "" if m.state == "online" else "dim "
    room = max(1, inner - GUTTER)
    lines = []
    plot = graph(buckets(m.cpu_history, room, frame.interval, frame.ticks), size[0], g)
    for i, row in enumerate(plot):
        label = f"CPU {percent(m.cpu)}" if i == len(plot) - 1 else ""
        lines.append(Text.assemble((f"{label:<{GUTTER}}", dim + "bold"), (row, "cyan")))
    if m.mem_total and m.mem_used is not None:
        amount = f" {m.mem_used / 2**30:.1f}/{m.mem_total / 2**30:.0f} GB"
        share = m.mem_used / m.mem_total
        full, rest = bar(share, max(1, room - len(amount)), g)
        lines.append(
            Text.assemble(
                (f"MEM {percent(100 * share)} ", dim + "bold"),
                (full, dim + "blue"),
                (rest, "dim"),
                (amount, dim + "bold"),
            )
        )
    else:
        lines.append(Text("MEM  n/a", "dim"))
    for gpu in m.gpus:
        lines += _gpu(gpu, inner, size[1], frame, g)
    for line in lines:
        line.truncate(inner)
    status = m.state.upper() if m.state != "online" else "online"
    title = Text.assemble((clean(m.name), "bold default"), "  ", (status, STATE_STYLE[m.state]))
    title.truncate(max(1, inner - 2))
    note = Text(cut(m.note, max(1, inner - 2), g), "yellow") if m.note else None
    return Panel(
        Group(*lines),
        title=title,
        subtitle=note,
        title_align="left",
        subtitle_align="left",
        box=g.frame,
        width=width,
        height=height,
        border_style="bright_black" if m.state == "online" else STATE_STYLE[m.state],
    )


def _summary(m: MachineView, width: int, frame: Frame, g: Glyphs) -> Text:
    memory = 100 * m.mem_used / m.mem_total if m.mem_total and m.mem_used is not None else None
    dim = "" if m.state == "online" else "dim "
    line = Text.assemble(
        (f"{cut(m.name, 12, g):<12}" if width >= 60 else cut(m.name, 12, g), "bold"),
        ("" if m.state == "online" else f" {m.state.upper()}", STATE_STYLE[m.state]),
        (f"  CPU {percent(m.cpu)}  MEM {percent(memory)}", dim + "default"),
        ("  GPU" + "".join(" " + percent(x.util) for x in m.gpus) if m.gpus else "", dim + "default"),
    )
    room = width - line.cell_len - 2
    if room >= 10:
        cells = buckets(m.cpu_history, min(room, 40), frame.interval, frame.ticks)
        line.pad_right(max(2, width - line.cell_len - len(cells)))
        line.append(graph(cells, 1, g)[0], "cyan")
    line.truncate(width)
    return line


def _rows(items: list, per_row: int) -> list[list]:
    return [items[i : i + per_row] for i in range(0, len(items), per_row)]


def _machines(frame: Frame, width: int, room: int, g: Glyphs) -> tuple[list[RenderableType], int]:
    per_row = max(1, min(len(frame.machines), width // MACHINE_WIDTH))
    rows = _rows(frame.machines, per_row)
    for size in SIZES:
        heights = [max(_machine_height(m, size) for m in row) for row in rows]
        if width >= 40 and sum(heights) <= room:
            out: list[RenderableType] = []
            for row, height in zip(rows, heights, strict=True):
                grid = Table.grid(padding=0)
                each = width // per_row
                widths = [each] * (per_row - 1) + [width - each * (per_row - 1)]
                grid.add_row(
                    *(_machine(m, w, height, size, frame, g) for m, w in zip(row, widths, strict=False))
                )
                out.append(grid)
            return out, sum(heights)
    shown = frame.machines if len(frame.machines) <= room else frame.machines[: max(0, room - 1)]
    lines: list[RenderableType] = [_summary(m, width, frame, g) for m in shown]
    if len(shown) < len(frame.machines) and room > 0:
        lines.append(Text(f"+{len(frame.machines) - len(shown)} more machines", "dim"))
    return lines, len(lines)


def _seconds(iso: str | None) -> float | None:
    return datetime.fromisoformat(iso).timestamp() if iso else None


def _times(v: RunView, now: float) -> tuple[str, str]:
    r = v.run
    submitted, started, finished = _seconds(r.submitted), _seconds(r.started), _seconds(r.finished)
    if r.state in FINISHED:
        took = span(finished - started) if finished and started else "-"
        return took, f"{span(now - finished)} ago" if finished else "-"
    since = started if r.state == "running" and started else submitted
    return span(now - since) if since else "-", ""


def pick(runs: list[RunView], room: int) -> list[RunView]:
    running = [v for v in runs if v.run.state == "running"]
    waiting = sorted(
        (v for v in runs if v.run.state == "waiting"), key=lambda v: (-v.run.priority, v.run.submitted)
    )
    finished = sorted(
        (v for v in runs if v.run.state in FINISHED),
        key=lambda v: v.run.finished or v.run.submitted,
        reverse=True,
    )
    active = running + waiting
    keep = min(len(finished), max(room // 3, room - len(active)))
    return active[: max(0, room - keep)] + finished[: max(0, keep)]


def _counts(runs: Iterable[RunView]) -> Text:
    n = Counter(v.run.state for v in runs)
    parts = [("running", "running"), ("waiting", "waiting"), ("failed", "failed"), ("done", "done")]
    if n["cancelled"]:
        parts.append(("cancelled", "cancelled"))
    return Text("  ").join(
        Text(f"{n[state]} {label}", STATE_STYLE[state] if n[state] else "dim") for state, label in parts
    )


def _queue(frame: Frame, width: int, height: int, g: Glyphs) -> RenderableType:
    if frame.jobs == "off":
        body = Text(
            "Jobs are off. Set enabled = true under [jobs] in the AHost config.", "yellow", no_wrap=True
        )
        return (
            body if height < 3 else Panel(body, title="QUEUE", title_align="left", box=g.frame, height=height)
        )
    stale = frame.jobs == "stale"
    counts = _counts(frame.runs) if frame.runs or not stale else Text("no data", STATE_STYLE["stale"])
    note = cut(frame.queue_note, max(1, width - 6), g)
    if height < 5:
        line = Text.assemble((note, STATE_STYLE["stale"])) if stale else counts
        line.truncate(width)
        return line
    room = height - 3
    shown = pick(frame.runs, room if len(frame.runs) <= room else room - 1)
    wide, middle, narrow = width >= 100, width >= 70, width >= 50
    table = Table(box=None, expand=True, padding=(0, 2, 0, 0), header_style="dim")
    table.add_column("STATE", width=9, no_wrap=True)
    table.add_column("RUN" if wide else "JOB", ratio=1, no_wrap=True, overflow="crop")
    if narrow:
        table.add_column("MACHINE", width=14 if wide else 10, no_wrap=True, overflow="crop")
    if middle:
        table.add_column("GPU", width=7, no_wrap=True, overflow="crop")
    table.add_column("TIME", width=8, no_wrap=True, justify="right")
    if middle:
        table.add_column("ENDED", width=11, no_wrap=True, justify="right")
        table.add_column("EXIT", width=4, no_wrap=True, justify="right")
    for v in shown:
        r = v.run
        took, ended = _times(v, frame.now)
        dim = "dim" if stale or r.state in ("done", "cancelled") else ""
        cells = [
            Text(r.state, STATE_STYLE[r.state]),
            Text(clean(r.id if wide else r.job or r.id), dim or "bold"),
        ]
        if narrow:
            cells.append(Text(clean(r.machine or "-"), dim))
        if middle:
            cells.append(Text(",".join(v.gpus) or "-", dim))
        cells.append(Text(took, dim))
        if middle:
            code = "" if r.exit_code is None else str(r.exit_code)
            cells += [Text(ended, dim), Text(code, "bold red" if r.exit_code else dim)]
        table.add_row(*cells)
    body: list[RenderableType] = [table] if shown else [Text("No runs." if not stale else "", "dim")]
    if len(shown) < len(frame.runs) and shown:
        body.append(Text(f"+{len(frame.runs) - len(shown)} more", "dim"))
    title = Text.assemble(("QUEUE  ", "bold default"), counts)
    title.truncate(max(1, width - 6))
    return Panel(
        Group(*body),
        title=title,
        title_align="left",
        subtitle=Text(note, STATE_STYLE["stale"]) if stale else None,
        subtitle_align="left",
        box=g.frame,
        height=height,
        border_style=STATE_STYLE["stale"] if stale else "bright_black",
    )


def render(frame: Frame, width: int, height: int, g: Glyphs = FULL) -> Group:
    clock = Text(time.strftime("%a %d %b  %H:%M:%S", time.localtime(frame.now)), "bold")
    if width < 40:
        clock = Text(time.strftime("%H:%M:%S", time.localtime(frame.now)), "bold")
    lines: list[RenderableType] = [_ends(Text.assemble(("AHOST", "bold cyan")), clock, width)]
    if height >= 12:
        lines += [Text(cut(w, width, g), "yellow") for w in frame.warnings[:3]]
    left = height - len(lines)
    wanted = 3 if frame.jobs == "off" else 3 + max(3, len(frame.runs))
    queue = min(wanted, max(6, height * 2 // 5)) if left >= 10 else 1
    machines, used = _machines(frame, width, max(0, left - queue), g)
    lines += machines
    if left > used:
        lines.append(_queue(frame, width, left - used, g))
    for line in lines:
        if isinstance(line, Text):
            line.truncate(width)
    return Group(*lines)
