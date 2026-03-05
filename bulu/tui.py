from __future__ import annotations

import logging
import os
import threading
import time
from collections import deque
from contextlib import contextmanager
from datetime import datetime

from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.text import Text

try:
    import msvcrt
    _HAS_KBHIT = True
except ImportError:
    _HAS_KBHIT = False

BANNER = r"""  ____        _
 | __ ) _   _| |_   _
 |  _ \| | | | | | | |
 | |_) | |_| | | |_| |
 |____/ \__,_|_|\__,_|"""

_MAX_LOG_LINES = 2000

_LEVEL_STYLE = {
    "DEBUG": "dim",
    "INFO": "green",
    "WARNING": "yellow",
    "ERROR": "bold red",
    "CRITICAL": "bold white on red",
}

_SCROLL_HINT = "  [dim]PageUp/PageDown scroll  |  Home/End jump  |  Arrow ↑↓ one line[/]"


class _LogHandler(logging.Handler):
    """Logging handler that appends formatted records to a shared deque."""

    def __init__(self, buffer: deque[Text]) -> None:
        super().__init__()
        self._buf = buffer

    def emit(self, record: logging.LogRecord) -> None:
        try:
            ts = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
            msg = self.format(record)

            line = Text()
            line.append(f"{ts} ", style="dim")
            line.append(f"{record.levelname:<8}", style=_LEVEL_STYLE.get(record.levelname, ""))
            line.append(f" {record.name}  ", style="cyan")
            line.append(msg)
            self._buf.append(line)
        except Exception:
            self.handleError(record)


class BuluTUI:
    """Split-screen terminal UI: fixed banner on top, scrollable logs below.

    Uses ``rich.live.Live`` with ``screen=True`` to keep the banner pinned.
    Keyboard scrolling (arrow keys, Page Up/Down, Home/End) lets the user
    navigate through the log history.
    """

    def __init__(self) -> None:
        force_terminal = os.name == "nt"
        self._console = Console(force_terminal=force_terminal)
        self._log_buf: deque[Text] = deque(maxlen=_MAX_LOG_LINES)
        self.log_handler = _LogHandler(self._log_buf)
        self._platforms: list[str] = []
        self._model = "auto"
        self._workspace = ""
        self._scroll_offset = 0
        self._running = False
        self._layout = self._build_layout()

    def update_header(
        self,
        platforms: list[str] | None = None,
        model: str | None = None,
        workspace: str | None = None,
    ) -> None:
        if platforms is not None:
            self._platforms = platforms
        if model is not None:
            self._model = model or "auto"
        if workspace is not None:
            self._workspace = workspace

    @contextmanager
    def start(self):
        """Context manager that runs the Live display and keyboard listener."""
        self._running = True
        if _HAS_KBHIT:
            threading.Thread(target=self._keyboard_loop, daemon=True).start()

        live = Live(
            get_renderable=self._get_renderable,
            console=self._console,
            screen=True,
            auto_refresh=True,
            refresh_per_second=4,
            vertical_overflow="crop",
        )
        with live:
            try:
                yield live
            finally:
                self._running = False

    # -- keyboard scrolling --------------------------------------------------

    def _keyboard_loop(self) -> None:
        while self._running:
            try:
                if msvcrt.kbhit():
                    ch = msvcrt.getch()
                    if ch in (b"\xe0", b"\x00"):
                        ch2 = msvcrt.getch()
                        if ch2 == b"H":
                            self._scroll_up(1)
                        elif ch2 == b"P":
                            self._scroll_down(1)
                        elif ch2 == b"I":
                            self._scroll_up(self._visible_lines())
                        elif ch2 == b"Q":
                            self._scroll_down(self._visible_lines())
                        elif ch2 == b"G":
                            self._scroll_to_top()
                        elif ch2 == b"O":
                            self._scroll_to_bottom()
            except Exception:
                pass
            time.sleep(0.03)

    def _visible_lines(self) -> int:
        return max(1, self._console.height - 16)

    def _scroll_up(self, n: int) -> None:
        total = len(self._log_buf)
        avail = self._visible_lines()
        max_off = max(0, total - avail)
        self._scroll_offset = min(self._scroll_offset + n, max_off)

    def _scroll_down(self, n: int) -> None:
        self._scroll_offset = max(0, self._scroll_offset - n)

    def _scroll_to_top(self) -> None:
        total = len(self._log_buf)
        avail = self._visible_lines()
        self._scroll_offset = max(0, total - avail)

    def _scroll_to_bottom(self) -> None:
        self._scroll_offset = 0

    # -- rendering -----------------------------------------------------------

    def _build_layout(self) -> Layout:
        layout = Layout(name="root")
        layout.split_column(
            Layout(name="header", size=12),
            Layout(name="logs", ratio=1),
        )
        return layout

    def _get_renderable(self) -> Layout:
        self._layout["header"].update(self._render_header())
        self._layout["logs"].update(self._render_logs())
        return self._layout

    def _render_header(self) -> Panel:
        parts = Text()
        for line in BANNER.splitlines():
            parts.append(line + "\n", style="bold cyan")
        parts.append("\n")
        parts.append("  == BuLu Agent Service ==\n", style="bold magenta")
        info = f"  Platforms: {', '.join(self._platforms) or 'none'}"
        info += f"  |  Model: {self._model}"
        if self._workspace:
            info += f"  |  Workspace: {self._workspace}"
        parts.append(info + "\n", style="green")
        parts.append("  /help for commands  |  Ctrl+C to stop", style="yellow")
        return Panel(parts, border_style="bright_blue", title="[bold bright_blue]BuLu[/]")

    def _render_logs(self) -> Panel:
        avail = self._visible_lines()
        lines = list(self._log_buf)
        total = len(lines)

        if self._scroll_offset == 0:
            visible = lines[-avail:] if total > avail else lines
        else:
            end = max(0, total - self._scroll_offset)
            start = max(0, end - avail)
            visible = lines[start:end]

        if self._scroll_offset > 0:
            title = f"[yellow]  ↑ {self._scroll_offset} lines above  |  End = latest [/]"
        else:
            title = "[dim]Logs (auto-scroll)[/]"

        if visible:
            group = Group(*visible)
        else:
            group = Text("Waiting for logs…", style="dim")

        subtitle = _SCROLL_HINT if _HAS_KBHIT else ""
        return Panel(group, border_style="dim", title=title, subtitle=subtitle)
