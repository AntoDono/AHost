from __future__ import annotations

import math
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from rich.console import Group
from rich.text import Text

from ..jobs.service import FINISHED
from .draw import FULL, Block, Glyphs, beside, box, clean, ends, fit
from .machine import NARROWEST, QUIET, Painter, Plan, make_plan
from .monitor import Frame, MachineView, RunView
from .theme import TRUECOLOR, Theme

SIDE_BY_SIDE = 60
QUEUE_LEAST = 6
RUN_STYLE = {
    "running": "bold green",
    "waiting": "bold yellow",
    "done": "default",
    "failed": "bold red",
    "cancelled": "bright_black",
}


def span(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02}s"
    if s < 86400:
        return f"{s // 3600}h {s % 3600 // 60:02}m"
    return f"{s // 86400}d {s % 86400 // 3600}h"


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
        Text(f"{n[state]} {label}", RUN_STYLE[state] if n[state] else QUIET) for state, label in parts
    )


@dataclass(frozen=True)
class Column:
    name: str
    width: int
    right: bool = False


def _columns(width: int) -> list[Column]:
    fixed = [Column("STATE", 9)]
    if width >= 50:
        fixed.append(Column("MACHINE", 16 if width >= 100 else 10))
    if width >= 70:
        fixed.append(Column("GPU", 7))
    fixed.append(Column("TIME", 8, True))
    if width >= 70:
        fixed += [Column("ENDED", 11, True), Column("EXIT", 4, True)]
    room = width - 5 - sum(c.width + 2 for c in fixed)
    return [fixed[0], Column("RUN" if width >= 100 else "JOB", max(1, room)), *fixed[1:]]


def _line(columns: list[Column], cells: dict[str, Text], g: Glyphs) -> Text:
    out = Text(" ")
    for c in columns:
        cell = cells.get(c.name, Text())
        if c.right:
            cell.pad_left(c.width - cell.cell_len)
        out.append_text(fit(cell, c.width, g)).append("  ")
    return out


def _run_line(v: RunView, columns: list[Column], frame: Frame, g: Glyphs) -> Text:
    r = v.run
    took, ended = _times(v, frame.now)
    tone = QUIET if frame.jobs == "stale" or r.state in ("done", "cancelled") else ""
    cells = {
        "STATE": Text(r.state, RUN_STYLE[r.state]),
        "RUN": Text(clean(r.id), tone or "bold"),
        "JOB": Text(clean(r.job or r.id), tone or "bold"),
        "MACHINE": Text(clean(r.machine or "-"), tone),
        "GPU": Text(",".join(v.gpus) or "-", tone),
        "TIME": Text(took, tone),
        "ENDED": Text(ended, tone),
        "EXIT": Text("" if r.exit_code is None else str(r.exit_code), "bold red" if r.exit_code else tone),
    }
    return _line(columns, cells, g)


def _queue(frame: Frame, width: int, height: int, g: Glyphs, theme: Theme) -> Block:
    if frame.jobs == "off":
        line = Text(" Jobs are off. Set enabled = true under [jobs] in the AHost config.", "yellow")
        if height < 3:
            return [fit(line, width, g)]
        return box([line], width, height, g, theme.queue_line, title=Text("queue", "bold default"))
    stale = frame.jobs == "stale"
    note = Text(clean(frame.queue_note), "yellow") if stale else None
    counts = _counts(frame.runs) if frame.runs or not stale else Text("no data", "bold yellow")
    if height < 5 or width < 24:
        return [fit(note or counts, width, g)]
    room = height - 3
    shown = pick(frame.runs, room if len(frame.runs) <= room else room - 1)
    columns = _columns(width)
    lines = [_line(columns, {c.name: Text(c.name, QUIET) for c in columns}, g)]
    lines += [_run_line(v, columns, frame, g) for v in shown]
    if len(shown) < len(frame.runs):
        lines.append(Text(f" +{len(frame.runs) - len(shown)} more", QUIET))
    if not frame.runs and not stale:
        lines = [Text(" No runs.", QUIET)]
    title = Text.assemble(("queue  ", "bold default"), counts)
    return box(lines, width, height, g, "yellow" if stale else theme.queue_line, title=title, bottom=note)


def _layout(machines: list[MachineView], width: int, room: int) -> tuple[Plan, int] | None:
    options = [
        (plan, per_row)
        for per_row in range(1, max(1, min(len(machines), width // NARROWEST)) + 1)
        if (plan := make_plan(machines, width // per_row, room // math.ceil(len(machines) / per_row)))
    ]
    return min(options, key=lambda o: (o[0].rank, width // o[1] < SIDE_BY_SIDE, -o[1]), default=None)


def _queue_height(frame: Frame, width: int, left: int, rows: int | None) -> int:
    if left < 10:
        return 1
    if frame.jobs == "off":
        return 3
    if rows is not None:
        return min(rows + 3, max(QUEUE_LEAST, left - len(frame.machines)))
    share = max(QUEUE_LEAST, math.ceil(left * 0.3))
    least = max(QUEUE_LEAST, min(share, 3 + len(frame.runs)))
    detail = _layout(frame.machines, width, left - least)
    for height in range(share, least, -1):
        found = _layout(frame.machines, width, left - height)
        if (found and found[0].rank) == (detail and detail[0].rank):
            return height
    return least


def _machines(frame: Frame, width: int, room: int, g: Glyphs, theme: Theme) -> Block:
    painter = Painter(frame, g, theme)
    machines = frame.machines
    layout = _layout(machines, width, room)
    if layout:
        plan, per_row = layout
        rows = [machines[i : i + per_row] for i in range(0, len(machines), per_row)]
        each = width // per_row
        out: Block = []
        for row in rows:
            widths = [each] * (per_row - 1) + [width - each * (per_row - 1)]
            blocks = [painter.machine(m, w, plan.height, plan) for m, w in zip(row, widths, strict=False)]
            out += [fit(line, width, g) for line in beside(blocks)]
        return out
    shown = machines if len(machines) <= room else machines[: max(0, room - 1)]
    lines = [painter.summary(m, width) for m in shown]
    if len(shown) < len(machines) and room > 0:
        lines.append(fit(Text(f"+{len(machines) - len(shown)} more machines", QUIET), width, g))
    return lines


def render(
    frame: Frame,
    width: int,
    height: int,
    g: Glyphs = FULL,
    theme: Theme = TRUECOLOR,
    queue_rows: int | None = None,
) -> Group:
    pattern = "%a %d %b  %H:%M:%S" if width >= 40 else "%H:%M:%S"
    clock = Text(time.strftime(pattern, time.localtime(frame.now)), "bold")
    lines = [ends(Text(" ahost", "bold"), clock.append(" "), width, g)]
    if height >= 12:
        lines += [fit(Text(f" {clean(w)}", "yellow"), width, g) for w in frame.warnings[:3]]
    left = height - len(lines)
    queue = _queue_height(frame, width, left, queue_rows)
    lines += _machines(frame, width, max(0, left - queue), g, theme)
    if len(lines) < height:
        lines += _queue(frame, width, height - len(lines), g, theme)
    return Group(*lines)
