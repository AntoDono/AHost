from __future__ import annotations

import os
import select
import signal
import sys
import termios
import time
import tty
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.live import Live
from rich.text import Text

from ..config import load
from .draw import ASCII, BLOCKS, CONSOLE, FULL, Glyphs, glyphs_for
from .monitor import Monitor
from .theme import Theme, theme_for
from .view import render

WAKE = 0.25
WARM_UP = (0.3, 0.7)
COLORS = {"truecolor": "truecolor", "256": "256", "16": "standard", "none": None}
GLYPHS = {"braille": FULL, "blocks": BLOCKS, "console": CONSOLE, "ascii": ASCII}


class Color(StrEnum):
    AUTO = "auto"
    TRUECOLOR = "truecolor"
    INDEXED = "256"
    ANSI = "16"
    NONE = "none"


class Drawing(StrEnum):
    AUTO = "auto"
    BRAILLE = "braille"
    BLOCKS = "blocks"
    CONSOLE = "console"
    ASCII = "ascii"


def screen(color: Color, glyphs: Drawing, gradient: bool = False) -> tuple[Console, Glyphs, Theme]:
    term = os.environ.get("TERM", "")
    console = Console()
    if color != Color.AUTO:
        console = Console(color_system=COLORS[color], no_color=False)
    elif term == "linux" and console.color_system:
        console = Console(color_system="standard")
    chosen = glyphs_for(console.encoding, term) if glyphs == Drawing.AUTO else GLYPHS[glyphs]
    return console, chosen, theme_for(console.color_system, gradient)


@contextmanager
def _keys() -> Iterator[int | None]:
    if not sys.stdin.isatty():
        yield None
        return
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        yield fd
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def _quit_pressed(fd: int | None, wait: float) -> bool:
    if fd is None:
        time.sleep(wait)
        return False
    if not select.select([fd], [], [], wait)[0]:
        return False
    keys = os.read(fd, 64)
    return not keys or b"q" in keys.lower()


def _stop(*_: object) -> None:
    raise KeyboardInterrupt


def _run(
    monitor: Monitor, console: Console, glyphs: Glyphs, theme: Theme, queue_rows: int | None = None
) -> None:
    def draw(advance: bool) -> None:
        try:
            frame = monitor.tick() if advance else monitor.frame()
            view = render(frame, *console.size, glyphs, theme, queue_rows)
            with console.capture():
                console.print(view)
        except Exception as e:
            view = Text(f"cannot draw this frame, trying again: {type(e).__name__}: {e}", "red")
        live.update(view, refresh=True)

    with _keys() as fd, Live(console=console, screen=True, auto_refresh=False) as live:
        monitor.poll()
        for pause in WARM_UP:
            if _quit_pressed(fd, pause):
                return
            monitor.poll()
            draw(False)
        due, size = time.monotonic(), console.size
        while True:
            now = time.monotonic()
            if now >= due:
                due = max(due + monitor.interval, now)
                draw(True)
                monitor.poll()
            elif console.size != size:
                draw(False)
            size = console.size
            if _quit_pressed(fd, min(WAKE, max(0.0, due - time.monotonic()))):
                return


def top(
    interval: Annotated[float, typer.Option(min=0.5, max=60, help="seconds between refreshes")] = 2.0,
    once: Annotated[bool, typer.Option("--once", help="print one frame and exit")] = False,
    color: Annotated[Color, typer.Option(help="colours to use; auto asks the terminal")] = Color.AUTO,
    glyphs: Annotated[
        Drawing, typer.Option(help="characters to draw with; auto picks console on a Linux console")
    ] = Drawing.AUTO,
    gradient: Annotated[
        bool, typer.Option("--gradient", help="shade graphs and bars by height; truecolor terminals only")
    ] = False,
    queue_rows: Annotated[
        int | None, typer.Option(min=2, help="runs the queue has room for (default: 30% of the screen)")
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="config file (default $AHOST_CONFIG or /etc/ahost/ahost.toml)"),
    ] = None,
) -> None:
    try:
        cfg = load(config)
    except FileNotFoundError as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(2) from None
    monitor = Monitor(cfg, interval)
    if once:
        console, drawing, theme = screen(color, glyphs, gradient)
        monitor.poll(wait=True)
        console.print(render(monitor.tick(), *console.size, drawing, theme, queue_rows))
        return
    if not sys.stdout.isatty():
        typer.secho("ahost top needs a terminal; use --once to print one frame", fg="red", err=True)
        raise typer.Exit(2)
    for name in ("COLUMNS", "LINES"):
        os.environ.pop(name, None)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGHUP, _stop)
    try:
        _run(monitor, *screen(color, glyphs, gradient), queue_rows)
    except KeyboardInterrupt:
        return
    except OSError:
        raise typer.Exit(1) from None
