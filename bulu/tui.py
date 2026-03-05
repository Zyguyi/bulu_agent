from __future__ import annotations

import logging
import os
from collections import deque
from datetime import datetime

from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.text import Text

BANNER = r"""  ____        _
 | __ ) _   _| |_   _
 |  _ \| | | | | | | |
 | |_) | |_| | | |_| |
 |____/ \__,_|_|\__,_|"""

_MAX_LOG_LINES = 500


class _LogHandler(logging.Handler):
    """Logging handler that appends formatted records to a shared deque."""

    def __init__(self, buffer: deque[Text]) -> None:
        super().__init__()
        self._buf = buffer

    def emit(self, record: logging.LogRecord) -> None:
        try:
            ts = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
            level = record.levelname
            msg = self.format(record)

            style_map = {
                "DEBUG": "dim",
                "INFO": "green",
                "WARNING": "yellow",
                "ERROR": "bold red",
                "CRITICAL": "bold white on red",
            }
            lvl_style = style_map.get(level, "")

            line = Text()
            line.append(f"{ts} ", style="dim")
            line.append(f"{level:<8}", style=lvl_style)
            line.append(f" {record.name}  ", style="cyan")
            line.append(msg)
            self._buf.append(line)
        except Exception:
            self.handleError(record)


class BuluTUI:
    """Split-screen terminal UI: fixed banner on top, scrolling logs below.

    Uses ``rich.live.Live`` to continuously re-render a Layout so the
    banner header always stays visible at the top of the terminal.
    """

    def __init__(self) -> None:
        # Force color on Windows so Rich renders styles in the IDE terminal
        force_terminal = os.name == "nt"
        self._console = Console(force_terminal=force_terminal)
        self._log_buf: deque[Text] = deque(maxlen=_MAX_LOG_LINES)
        self.log_handler = _LogHandler(self._log_buf)
        self._platforms: list[str] = []
        self._model = "auto"
        self._workspace = ""
        self._layout = self._build_layout()
        self._live: Live | None = None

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

    def start(self) -> Live:
        self._live = Live(
            get_renderable=self._get_renderable,
            console=self._console,
            screen=True,
            auto_refresh=True,
            refresh_per_second=4,
            vertical_overflow="crop",
        )
        return self._live

    # -- internals -----------------------------------------------------------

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
        info += f"  |  Workspace: {self._workspace}"
        parts.append(info + "\n", style="green")
        parts.append("  /help for commands  |  Ctrl+C to stop", style="yellow")

        return Panel(parts, border_style="bright_blue", title="[bold bright_blue]BuLu[/]")

    def _render_logs(self) -> Panel:
        available = self._console.height - 14
        if available < 1:
            available = 10

        lines = list(self._log_buf)
        visible = lines[-available:] if len(lines) > available else lines

        group = Group(*visible) if visible else Text("Waiting for logs...", style="dim")
        return Panel(group, border_style="dim", title="[dim]Logs[/]")
