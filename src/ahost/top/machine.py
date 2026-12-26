from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from rich.text import Text

from ..jobs.nomad import HostStats
from .draw import (
    WINDOW,
    Block,
    Glyphs,
    beside,
    box,
    clean,
    ends,
    fit,
    graph,
    level,
    meter,
)
from .monitor import Frame, GpuView, MachineView
from .theme import Ramp, Theme

STATE_STYLE = {"online": "bold green", "offline": "bold red", "stale": "bold yellow"}
LABEL = "default"
QUIET = "bright_black"
CORE_BARS = (6, 3, 1)
CARD_WIDTHS = (36, 27)
NARROWEST = 40
CPU_ROWS = 8
WARM, HOT = 75, 90
WARM_C, HOT_C = 70, 85
CALM = ("avail", "cache")


def percent(v: float | None) -> str:
    return " n/a" if v is None else f"{min(100, round(v)):>3}%"


def size(v: float | None) -> str:
    if v is None:
        return "n/a"
    for unit in ("B", "K", "M", "G"):
        if v < 1000:
            return f"{v:.0f}{unit}" if unit == "B" or v >= 99.95 else f"{v:.1f}{unit}"
        v /= 1024
    return f"{v:.1f}T"


def rate(v: float | None) -> str:
    return "n/a" if v is None else f"{size(v)}/s"


def uptime(seconds: int) -> str:
    days, hours = seconds // 86400, seconds % 86400 // 3600
    return f"up {days}d {hours}h" if days else f"up {hours}h {seconds % 3600 // 60}m"


@dataclass(frozen=True)
class Plan:
    rank: int
    card_width: int
    cores: bool
    boxes: bool
    cards: bool
    cpu: int
    mid: int
    gpu: int

    @property
    def height(self) -> int:
        return 2 + self.cpu + self.mid + self.gpu


class Painter:
    def __init__(self, frame: Frame, g: Glyphs, theme: Theme) -> None:
        self.frame = frame
        self.g = g
        self.theme = theme

    def _graph(
        self,
        history: list[float | None],
        width: int,
        rows: int,
        ramp: Ramp,
        top: float = 100.0,
        below: bool = False,
    ) -> Block:
        return graph(history, width, rows, ramp, self.g, self.frame.interval, self.frame.ticks, top, below)

    def _core_grid(self, cores: list[float], rows: int, width: int) -> tuple[int, int]:
        columns = math.ceil(len(cores) / rows) if rows > 0 else 0
        for bar in CORE_BARS:
            if columns and columns * (bar + 10) - 1 <= width * 0.64:
                return columns, bar
        return 0, 0

    def _cores(self, cores: list[float], rows: int, columns: int, bar: int, fresh: bool) -> Block:
        lines = []
        deep = math.ceil(len(cores) / columns)
        for row in range(rows):
            line = Text()
            for column in range(columns):
                i = column * deep + row
                if column:
                    line.append(" ")
                if row >= deep or i >= len(cores):
                    line.append(" " * (bar + 9))
                    continue
                line.append(f"{i:>3}", QUIET)
                line.append(" ")
                share = cores[i] / 100
                if bar == 1:
                    line.append(level(share, self.g), self.theme.cpu.at(share) if fresh else QUIET)
                else:
                    line.append_text(meter(share, bar, self.theme.cpu, self.g, fresh))
                line.append(" " + percent(cores[i]), self._tone(cores[i], fresh))
            lines.append(line)
        return lines

    def cpu(self, m: MachineView, width: int, height: int, cores: bool, memory: bool) -> Block:
        stats = m.stats
        fresh = m.state == "online"
        inner, rows = width - 4, height - 2 - memory
        values = stats.cores if stats else []
        columns, bar = self._core_grid(values, rows, inner) if cores else (0, 0)
        side = columns * (bar + 10) - 1 if columns else 0
        plot = self._graph(m.cpu_history, inner - (side + 2 if side else 0), rows, self.theme.cpu)
        if side:
            plot = beside([plot, self._cores(values, rows, columns, bar, fresh)], gap=2)
        if memory:
            plot.append(self._memory_line(stats, inner, fresh))
        cpu = stats.cpu_percent if stats else None
        load = Text("load " + " ".join(f"{x:.2f}" for x in stats.load)) if stats and stats.load else None
        return box(
            [Text(" ") + line for line in plot],
            width,
            height,
            self.g,
            self.theme.line,
            title=Text.assemble(
                ("cpu ", self.theme.cpu_title),
                (percent(cpu).strip(), self._tone(cpu, fresh, "default")),
            ),
            right=Text(f"{len(values)} threads") if values else None,
            bottom=load,
        )

    @staticmethod
    def _ink(color: str, fresh: bool) -> str:
        return f"bold {color}" if fresh else QUIET

    def _tone(
        self, value: float | None, fresh: bool, normal: str = "", limits: tuple[int, int] = (WARM, HOT)
    ) -> str:
        if not fresh:
            return QUIET
        warm, hot = limits
        if value is not None and value >= warm:
            return f"bold {self.theme.hot if value >= hot else self.theme.warm}"
        return f"bold {normal}" if normal else ""

    def _memory_line(self, stats: HostStats | None, width: int, fresh: bool) -> Text:
        if not stats or not stats.mem_total:
            return Text("mem n/a", QUIET)
        used = stats.mem_total - stats.mem_available
        share = used / stats.mem_total
        amount = Text(f" {size(used)}/{size(stats.mem_total)}")
        left = Text.assemble(("mem ", LABEL), (percent(100 * share), self._tone(100 * share, fresh)), " ")
        left.append_text(meter(share, width - left.cell_len - amount.cell_len, self.theme.mem, self.g, fresh))
        return left.append_text(amount)

    def _amounts(
        self, rows: list[tuple[str, float | None, str]], width: int, height: int, ramp: Ramp, fresh: bool
    ) -> Block:
        if not rows:
            return [Text(" n/a", QUIET)]
        inner = width - 4
        tall = height - 2 >= 2 * len(rows)
        most = max(len(amount) for _, _, amount in rows)
        lines = []
        for name, share, amount in rows:
            right = Text(amount, "" if fresh else QUIET)
            used = None if share is None else 100 * share
            value = Text(percent(used), self._tone(None if name in CALM else used, fresh))
            if tall:
                lines.append(Text(" ") + ends(Text(name, LABEL), right, inner, self.g))
                bar = meter(share, inner - 5, ramp, self.g, fresh) if share is not None else Text()
                lines.append(Text(" ") + bar.append(" ").append_text(value if share is not None else Text()))
            else:
                label = min(10, max(5, inner // 4))
                line = fit(Text(name, LABEL), label, self.g)
                room = inner - label - 6 - most
                if room >= 3:
                    bar = Text(" " * room) if share is None else meter(share, room, ramp, self.g, fresh)
                    line.append(" ").append_text(bar)
                line.append_text(value)
                lines.append(Text(" ") + ends(line, right, inner, self.g))
        return lines

    def mem(self, m: MachineView, width: int, height: int) -> Block:
        s = m.stats
        rows: list[tuple[str, float | None, str]] = []
        if s and s.mem_total:
            total = s.mem_total
            rows = [
                (name, value / total, size(value))
                for name, value in (
                    ("used", total - s.mem_available),
                    ("avail", s.mem_available),
                    ("cache", s.mem_cached),
                )
            ]
            if s.swap_total is None:
                rows.append(("swap", None, "n/a"))
            elif s.swap_total:
                rows.append(("swap", (s.swap_used or 0) / s.swap_total, size(s.swap_used)))
        return box(
            self._amounts(rows, width, height, self.theme.mem, m.state == "online"),
            width,
            height,
            self.g,
            self.theme.line,
            title=Text("mem", self.theme.mem_title),
            right=Text(size(s.mem_total)) if s and s.mem_total else None,
        )

    def disk(self, m: MachineView, width: int, height: int) -> Block:
        s = m.stats
        disks = s.disks if s else []
        room = height - 2
        shown = disks[:room]
        rows = [(clean(d.mount), d.used / d.total, f"{size(d.used)}/{size(d.total)}") for d in shown]
        io = Text("io n/a", QUIET)
        if s and s.disk_read is not None:
            io = Text(f"r {rate(s.disk_read)} w {rate(s.disk_write)}")
            if io.cell_len > width - 6:
                io = Text(f"r{size(s.disk_read)} w{size(s.disk_write)}")
        more = f"+{len(disks) - len(shown)}" if len(disks) > len(shown) else ""
        return box(
            self._amounts(rows, width, height, self.theme.disk, m.state == "online"),
            width,
            height,
            self.g,
            self.theme.line,
            title=Text("disk", self.theme.disk_title),
            right=Text(more),
            bottom=io,
        )

    def _traffic(
        self,
        name: Literal["up", "down"],
        now: float | None,
        history: list[float | None],
        width: int,
        rows: int,
        m: MachineView,
    ) -> tuple[Block, Text]:
        ramp = self.theme.up if name == "up" else self.theme.down
        recent = history[-math.ceil(WINDOW / self.frame.interval) :]
        peak = max((v for v in recent if v is not None), default=0.0)
        label = Text.assemble(
            (f"{name:<5}", self._ink(ramp.at(1), m.state == "online")),
            (rate(now), "" if m.state == "online" else QUIET),
        )
        most = next(
            (t for t in (f"peak {rate(peak)}", f"peak {size(peak)}") if label.cell_len + len(t) < width), ""
        )
        if most:
            label = ends(label, Text(most, QUIET), width, self.g)
        return self._graph(history, width, rows, ramp, peak or 1.0, below=name == "down"), label

    def net(self, m: MachineView, width: int, height: int) -> Block:
        s = m.stats
        inner, rows = width - 4, height - 2
        lines: Block = []
        if s and s.net_down is not None:
            half = (rows - 2) // 2
            up, up_label = self._traffic("up", s.net_up, m.up_history, inner, rows - 2 - half, m)
            down, down_label = self._traffic("down", s.net_down, m.down_history, inner, half, m)
            lines = [up_label, *up, *down, down_label]
        else:
            lines = [Text("n/a", QUIET)]
            if s and inner >= 22:
                lines.append(Text("not reported by Nomad", QUIET))
        return box(
            [Text(" ") + line for line in lines],
            width,
            height,
            self.g,
            self.theme.line,
            title=Text("net", self.theme.net_title),
        )

    def middle(self, m: MachineView, width: int, height: int) -> Block:
        parts: list[Callable[[MachineView, int, int], Block]] = [self.mem, self.disk, self.net]
        parts = parts[: 3 if width >= 57 else 2 if width >= 38 else 1]
        each = width // len(parts)
        widths = [each] * (len(parts) - 1) + [width - each * (len(parts) - 1)]
        return beside([part(m, w, height) for part, w in zip(parts, widths, strict=True)])

    @staticmethod
    def _state(gpu: GpuView) -> Text:
        if gpu.in_use:
            return Text("in use", "default")
        return Text("free", "bold green") if gpu.healthy else Text("unhealthy", "bold red")

    def _heat(self, gpu: GpuView, detail: Literal["limit", "power", "temp"]) -> Text:
        temp = "n/a" if gpu.temp is None else f"{gpu.temp:.0f}C"
        style = self._tone(gpu.temp, gpu.fresh, limits=(WARM_C, HOT_C))
        line = Text.assemble((temp, style))
        if gpu.power is not None and detail != "temp":
            most = f"/{gpu.power_limit:.0f}" if detail == "limit" and gpu.power_limit else ""
            line.append(f"  {gpu.power:.0f}{most}W", "" if gpu.fresh else QUIET)
        return line

    @staticmethod
    def _gpu_memory(gpu: GpuView) -> tuple[float | None, str]:
        if gpu.used_mib is None or not gpu.total_mib:
            return None, "n/a"
        return gpu.used_mib / gpu.total_mib, f"{gpu.used_mib / 1024:.1f}/{gpu.total_mib / 1024:.0f}G"

    def card(self, gpu: GpuView, width: int, height: int) -> Block:
        inner, rows = width - 4, height - 3
        plot = self._graph(gpu.history, inner - 5, rows, self.theme.gpu)
        lines = []
        for i, line in enumerate(plot):
            util = percent(gpu.util) if i == len(plot) - 1 else ""
            ink = self._tone(gpu.util, gpu.fresh, "default")
            lines.append(Text.assemble(" ", (f"{util:<5}", ink), line))
        share, amount = self._gpu_memory(gpu)
        bar = meter(share, inner - 6 - len(amount), self.theme.vram, self.g, gpu.fresh)
        lines.append(Text.assemble((" vram ", LABEL), bar, f" {amount}"))
        title = Text.assemble((f"gpu{gpu.label} ", self.theme.gpu_title), clean(gpu.name))
        room = width - title.cell_len - 8
        options = [self._heat(gpu, "limit"), self._heat(gpu, "power"), self._heat(gpu, "temp")]
        return box(
            lines,
            width,
            height,
            self.g,
            self.theme.line,
            title=title,
            right=next((heat for heat in options if heat.cell_len <= room), options[-1]),
            bottom=self._state(gpu),
        )

    def cards(self, gpus: list[GpuView], width: int, height: int, card_width: int) -> Block:
        columns = _columns(len(gpus), width, card_width)
        rows = [gpus[i : i + columns] for i in range(0, len(gpus), columns)]
        out: Block = []
        for n, row in enumerate(rows):
            tall = height // len(rows) + (n < height % len(rows))
            cells = columns if len(rows) > 1 else len(row)
            each = width // cells
            blocks = [
                self.card(gpu, width - each * (cells - 1) if i == cells - 1 else each, tall)
                for i, gpu in enumerate(row)
            ]
            out += [fit(line, width, self.g) for line in beside(blocks)]
        return out

    def gpu_list(self, gpus: list[GpuView], width: int, height: int) -> Block:
        lines = []
        for gpu in gpus[: height - 2]:
            share, amount = self._gpu_memory(gpu)
            ink = self._tone(gpu.util, gpu.fresh, "default")
            left = Text.assemble((f" {gpu.label} ", LABEL), (percent(gpu.util), ink), " ")
            bar = max(0, min(16, width - 48))
            left.append_text(meter(share, bar, self.theme.vram, self.g, gpu.fresh)).append(f" {amount} ")
            left.append_text(self._state(gpu))
            lines.append(ends(left, self._heat(gpu, "power").append(" "), width - 2, self.g))
        hidden = len(gpus) - len(lines)
        more = Text(f"+{hidden}") if hidden > 0 else None
        return box(
            lines,
            width,
            height,
            self.g,
            self.theme.line,
            title=Text("gpu", self.theme.gpu_title),
            right=more,
        )

    def machine(self, m: MachineView, width: int, height: int, plan: Plan) -> Block:
        inner = width - 2
        extra = 0 if m.gpus else plan.gpu
        if m.stats is None and not m.gpus:
            body: Block = [Text(), Text(" no readings yet", QUIET)]
        else:
            body = self.cpu(m, inner, plan.cpu + extra, plan.cores, memory=not plan.boxes)
            if plan.boxes:
                body += self.middle(m, inner, plan.mid)
            if m.gpus and plan.cards:
                body += self.cards(m.gpus, inner, plan.gpu, plan.card_width)
            elif m.gpus:
                body += self.gpu_list(m.gpus, inner, plan.gpu)
        status = m.state if m.state == "online" else m.state.upper()
        up = m.stats.uptime if m.stats and m.state == "online" else None
        return box(
            body,
            width,
            height,
            self.g,
            self.theme.line,
            title=Text.assemble(
                (clean(m.name), self.theme.frame_title), "  ", (status, STATE_STYLE[m.state])
            ),
            right=Text(uptime(up)) if up is not None else None,
            bottom=Text(clean(m.note), "yellow") if m.note else None,
        )

    def summary(self, m: MachineView, width: int) -> Text:
        s = m.stats
        memory = 100 * (1 - s.mem_available / s.mem_total) if s and s.mem_total else None
        tone = "" if m.state == "online" else QUIET
        line = Text(clean(m.name)[:12].ljust(12 if width >= 60 else 0), LABEL)
        if m.state != "online":
            line = Text.assemble(line, (f" {m.state.upper()}", STATE_STYLE[m.state]))
        cpu = percent(s.cpu_percent if s else None)
        line = Text.assemble(line, (f"  cpu {cpu}  mem {percent(memory)}", tone))
        if m.gpus:
            line.append("  gpu" + "".join(" " + percent(x.util) for x in m.gpus), tone)
        room = min(40, width - line.cell_len - 2)
        if room >= 10:
            line.pad_right(width - line.cell_len - room)
            line.append_text(self._graph(m.cpu_history, room, 1, self.theme.cpu)[0])
        return fit(line, width, self.g)


def _columns(cards: int, width: int, card_width: int) -> int:
    most = max(1, min(cards, width // card_width))
    return next((n for n in range(most, 0, -1) if cards % n == 0), 1) if cards <= 2 * most else most


def _core_rows(threads: int, width: int) -> int:
    return math.ceil(threads / max(1, int((width * 0.64 + 1) // (CORE_BARS[-1] + 10))))


def make_plan(machines: list[MachineView], width: int, height: int) -> Plan | None:
    if width < NARROWEST:
        return None
    inner = width - 2
    threads = max((len(m.stats.cores) for m in machines if m.stats), default=0)
    counts = [len(m.gpus) for m in machines if m.gpus]
    core_rows = max(4, _core_rows(threads, inner - 4))
    listed = max(counts) + 2 if counts else 0
    options = [
        (cores, boxes, True, cpu, mid, card_width)
        for cores, boxes, cpu, mid in (
            (True, True, core_rows + 2, 6),
            (False, True, 6, 6),
            (False, False, 6, 0),
        )
        for card_width in CARD_WIDTHS
    ]
    options += [(False, False, False, cpu, 0, 0) for cpu in (5, 4)]
    for rank, (cores, boxes, cards, cpu, mid, card_width) in enumerate(options):
        rows = max((math.ceil(n / _columns(n, inner, card_width)) for n in counts), default=0) if cards else 0
        gpu = 4 * rows if cards else listed
        spare = height - 2 - cpu - mid - gpu
        if spare < 0:
            continue
        more_mid = min(4, spare // 3) if boxes else 0
        more_gpu = min((spare - more_mid) // 2, 6 * rows)
        more_cpu = spare - more_mid - more_gpu
        if rows:
            over = max(0, cpu + more_cpu - max(cpu, CPU_ROWS + 2, height // 6))
            to_mid = min(over, 4 - more_mid) if boxes else 0
            more_cpu, more_mid, more_gpu = more_cpu - over, more_mid + to_mid, more_gpu + over - to_mid
        return Plan(
            rank=rank,
            card_width=card_width,
            cores=cores,
            boxes=boxes,
            cards=cards,
            cpu=cpu + more_cpu,
            mid=mid + more_mid,
            gpu=gpu + more_gpu,
        )
    return None
