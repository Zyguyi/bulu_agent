from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time

from typing import Callable

from bulu.config import CursorConfig
from bulu.models.schemas import TaskResult, TaskStatus

ProgressCallback = Callable[[str, str], None]  # (tag, line) -> None

logger = logging.getLogger(__name__)

# Platform reply limits (chars). Leave headroom for wrapper text.
DINGTALK_MAX_CHARS = 18_000
WECHAT_WORK_MAX_CHARS = 1800

_TAG_THINK = "\u2728"   # stderr -- thinking / progress
_TAG_OUT   = "\u2709"   # stdout -- model output


class CursorAgentExecutor:
    """Runs the Cursor CLI `agent` command as a subprocess and collects output."""

    def __init__(self, config: CursorConfig) -> None:
        self.api_key = config.api_key
        self.default_workspace = config.workspace
        self.timeout = config.timeout_seconds
        self.default_model = config.model

    async def execute(
        self,
        task_id: str,
        prompt: str,
        workspace: str | None = None,
        session_id: str | None = None,
        model: str | None = None,
        mode: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> TaskResult:
        workspace = workspace or self.default_workspace
        cmd = self._build_command(prompt, workspace, session_id, model, mode)
        logger.info("[%s] Starting cursor agent (session=%s)", task_id, session_id or "new")

        start = time.monotonic()
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            stdout_lines: list[str] = []
            stderr_lines: list[str] = []

            async def _stream(stream: asyncio.StreamReader, buf: list[str], tag: str) -> None:
                while True:
                    line = await stream.readline()
                    if not line:
                        break
                    decoded = line.decode("utf-8", errors="replace").rstrip()
                    if decoded:
                        buf.append(decoded)
                        logger.info("[%s] %s %s", task_id, tag, decoded)
                        if on_progress:
                            on_progress(tag, decoded)

            try:
                await asyncio.wait_for(
                    asyncio.gather(
                        _stream(proc.stdout, stdout_lines, _TAG_OUT),
                        _stream(proc.stderr, stderr_lines, _TAG_THINK),
                    ),
                    timeout=self.timeout,
                )
                await proc.wait()
            except asyncio.TimeoutError:
                proc.kill()
                raise

            elapsed = time.monotonic() - start
            stdout = "\n".join(stdout_lines)
            stderr = "\n".join(stderr_lines)

            if proc.returncode == 0:
                output, new_session_id = self._parse_json_output(stdout)
                return TaskResult(
                    task_id=task_id,
                    status=TaskStatus.COMPLETED,
                    output=output,
                    elapsed_seconds=round(elapsed, 2),
                    session_id=new_session_id,
                )
            else:
                error_msg = stderr.strip() or stdout.strip() or f"Exit code {proc.returncode}"
                return TaskResult(
                    task_id=task_id,
                    status=TaskStatus.FAILED,
                    error=self.truncate(error_msg),
                    elapsed_seconds=round(elapsed, 2),
                )

        except asyncio.TimeoutError:
            elapsed = time.monotonic() - start
            logger.error("[%s] Cursor agent timed out after %.1fs", task_id, elapsed)
            return TaskResult(
                task_id=task_id,
                status=TaskStatus.FAILED,
                error=f"Task timed out after {self.timeout}s",
                elapsed_seconds=round(elapsed, 2),
            )
        except FileNotFoundError:
            return TaskResult(
                task_id=task_id,
                status=TaskStatus.FAILED,
                error="Cursor CLI ('agent') not found. Make sure it is installed and on PATH.",
                elapsed_seconds=0.0,
            )
        except Exception as exc:
            elapsed = time.monotonic() - start
            logger.exception("[%s] Unexpected error", task_id)
            return TaskResult(
                task_id=task_id,
                status=TaskStatus.FAILED,
                error=str(exc),
                elapsed_seconds=round(elapsed, 2),
            )

    def _build_command(
        self,
        prompt: str,
        workspace: str,
        session_id: str | None = None,
        model: str | None = None,
        mode: str | None = None,
    ) -> list[str]:
        agent_bin = _find_agent_cli()
        cmd = [agent_bin]
        if self.api_key:
            cmd += ["--api-key", self.api_key]
        cmd += [
            "-p",
            "--force",
            "--trust",
            "--output-format", "json",
        ]
        effective_model = model or self.default_model
        if effective_model:
            cmd += ["--model", effective_model]
        if mode in ("plan", "ask"):
            cmd += ["--mode", mode]
        if session_id:
            cmd += ["--resume", session_id]
        if workspace:
            cmd += ["--workspace", workspace]
        cmd.append(prompt)
        return cmd

    def _parse_json_output(self, raw: str) -> tuple[str, str]:
        """Parse JSON output and return (result_text, session_id)."""
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                text = data.get("result", data.get("text", raw.strip()))
                sid = data.get("session_id", "")
                return text, sid
        except (json.JSONDecodeError, TypeError):
            pass
        return raw.strip(), ""

    @staticmethod
    def truncate(text: str, max_chars: int = DINGTALK_MAX_CHARS) -> str:
        if len(text) <= max_chars:
            return text
        half = (max_chars - 40) // 2
        return text[:half] + "\n\n... (truncated) ...\n\n" + text[-half:]


def _find_agent_cli() -> str:
    """Locate the Cursor agent CLI, checking common install paths."""
    found = shutil.which("agent")
    if found:
        return found

    # Common Windows install path
    local = os.path.join(
        os.environ.get("LOCALAPPDATA", ""), "cursor-agent", "agent.cmd"
    )
    if os.path.isfile(local):
        return local

    return "agent"
