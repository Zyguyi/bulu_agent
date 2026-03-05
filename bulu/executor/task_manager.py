from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from bulu.config import CursorConfig
from bulu.executor.cursor_agent import CursorAgentExecutor, _TAG_THINK, _TAG_OUT
from bulu.models.schemas import ReplyContext, TaskRequest, TaskResult, TaskStatus

logger = logging.getLogger(__name__)

_MAX_HISTORY = 200
_STATE_FILE = Path("data/state.json")
_PROGRESS_LINES = 50  # max progress lines to keep per task


@dataclass
class ActiveTask:
    """Snapshot of a currently-running task for progress queries."""

    task_id: str
    prompt: str
    start_time: float
    think_lines: list[str] = field(default_factory=list)
    output_lines: list[str] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def append(self, tag: str, line: str) -> None:
        with self._lock:
            buf = self.think_lines if tag == _TAG_THINK else self.output_lines
            buf.append(line)
            if len(buf) > _PROGRESS_LINES:
                del buf[: len(buf) - _PROGRESS_LINES]

    def summary(self) -> str:
        elapsed = time.monotonic() - self.start_time
        with self._lock:
            last_think = self.think_lines[-1] if self.think_lines else ""
            last_out = self.output_lines[-1] if self.output_lines else ""
            think_count = len(self.think_lines)
            out_count = len(self.output_lines)
        parts = [f"Task {self.task_id[:12]} running for {elapsed:.0f}s"]
        parts.append(f"Prompt: {self.prompt[:80]}…" if len(self.prompt) > 80 else f"Prompt: {self.prompt}")
        if think_count:
            parts.append(f"Thinking ({think_count} lines): {last_think[:120]}")
        if out_count:
            parts.append(f"Output ({out_count} lines): {last_out[:120]}")
        if not think_count and not out_count:
            parts.append("Waiting for model response…")
        return "\n".join(parts)


class TaskManager:
    """Async task queue that serializes Cursor agent execution.

    Only *max_concurrency* tasks run at once (default 1) because each
    Cursor agent invocation is heavy. Incoming requests are queued and
    processed in FIFO order.

    Conversation state (session IDs, model/mode overrides) is persisted
    to ``data/state.json`` so it survives service restarts.
    """

    def __init__(self, config: CursorConfig, max_concurrency: int = 3) -> None:
        self.executor = CursorAgentExecutor(config)
        self._max_turns = config.max_session_turns
        self._prompt_prefix = config.prompt_prefix
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._history: OrderedDict[str, TaskResult] = OrderedDict()
        self._sessions: dict[str, str] = {}
        self._turns: dict[str, int] = {}
        self._models: dict[str, str] = {}
        self._modes: dict[str, str] = {}
        self._rules: dict[str, list[str]] = {}  # conversation_id -> persistent rules
        self._active_tasks: dict[str, ActiveTask] = {}  # conversation_id -> running task
        self._reply_callback: _ReplyCallback | None = None
        self._load_state()

    # -- persistence ---------------------------------------------------------

    def _load_state(self) -> None:
        if not _STATE_FILE.exists():
            return
        try:
            data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
            self._sessions = data.get("sessions", {})
            self._turns = data.get("turns", {})
            self._models = data.get("models", {})
            self._modes = data.get("modes", {})
            self._rules = data.get("rules", {})
            logger.info(
                "Restored state: %d sessions, %d model overrides, %d mode overrides",
                len(self._sessions), len(self._models), len(self._modes),
            )
        except Exception:
            logger.warning("Failed to load state file, starting fresh", exc_info=True)

    def _save_state(self) -> None:
        try:
            _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "sessions": self._sessions,
                "turns": self._turns,
                "models": self._models,
                "modes": self._modes,
                "rules": self._rules,
            }
            _STATE_FILE.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            logger.warning("Failed to save state file", exc_info=True)

    # -- per-conversation settings -------------------------------------------

    def set_model(self, conversation_id: str, model: str) -> None:
        self._models[conversation_id] = model
        self._save_state()

    def get_model(self, conversation_id: str) -> str:
        return self._models.get(conversation_id, "")

    def set_mode(self, conversation_id: str, mode: str) -> None:
        self._modes[conversation_id] = mode
        self._save_state()

    def get_mode(self, conversation_id: str) -> str:
        return self._modes.get(conversation_id, "")

    def reset_session(self, conversation_id: str) -> None:
        self._sessions.pop(conversation_id, None)
        self._turns.pop(conversation_id, None)
        self._save_state()

    def get_session_info(self, conversation_id: str) -> tuple[int, int]:
        """Return (current_turns, max_turns) for a conversation."""
        return self._turns.get(conversation_id, 0), self._max_turns

    # -- persistent rules ----------------------------------------------------

    def add_rule(self, conversation_id: str, rule: str) -> int:
        rules = self._rules.setdefault(conversation_id, [])
        rules.append(rule)
        self._save_state()
        return len(rules)

    def list_rules(self, conversation_id: str) -> list[str]:
        return self._rules.get(conversation_id, [])

    def del_rule(self, conversation_id: str, index: int) -> str | None:
        rules = self._rules.get(conversation_id, [])
        if 0 <= index < len(rules):
            removed = rules.pop(index)
            self._save_state()
            return removed
        return None

    def clear_rules(self, conversation_id: str) -> int:
        count = len(self._rules.get(conversation_id, []))
        self._rules.pop(conversation_id, None)
        self._save_state()
        return count

    # -- active task progress ------------------------------------------------

    def has_active_task(self, conversation_id: str) -> bool:
        return conversation_id in self._active_tasks

    def get_progress(self, conversation_id: str) -> str | None:
        """Return a human-readable progress summary, or None if idle."""
        active = self._active_tasks.get(conversation_id)
        if not active:
            return None
        return active.summary()

    # -- public API ----------------------------------------------------------

    async def submit(
        self,
        prompt: str,
        reply_ctx: ReplyContext,
        workspace: str | None = None,
    ) -> TaskResult:
        """Submit a task, wait for completion, and send the reply."""

        conv_id = reply_ctx.conversation_id
        model = self._models.get(conv_id, "") if conv_id else ""
        mode = self._modes.get(conv_id, "") if conv_id else ""

        # Auto-reset when turn limit reached
        session_id = self._sessions.get(conv_id) if conv_id else None
        if conv_id and self._max_turns > 0:
            turns = self._turns.get(conv_id, 0)
            if turns >= self._max_turns and session_id:
                logger.info("Session %s auto-reset after %d turns", conv_id[:16], turns)
                session_id = None
                self._sessions.pop(conv_id, None)
                self._turns[conv_id] = 0

        # Wrap prompt with system instructions + rules on first turn of a session
        effective_prompt = prompt
        if not session_id:
            parts: list[str] = []
            if self._prompt_prefix:
                parts.append(self._prompt_prefix)
            rules = self._rules.get(conv_id, []) if conv_id else []
            if rules:
                rules_text = "\n".join(f"- {r}" for r in rules)
                parts.append(f"User rules (always follow):\n{rules_text}")
            if parts:
                effective_prompt = f"[System: {chr(10).join(parts)}]\n\n{prompt}"

        task = TaskRequest(prompt=effective_prompt, workspace=workspace)
        logger.info(
            "[%s] Task queued (session=%s, turn=%d/%d, model=%s, mode=%s): %.80s…",
            task.task_id, session_id or "new",
            self._turns.get(conv_id, 0) + 1 if conv_id else 1,
            self._max_turns,
            model or "default", mode or "agent", prompt,
        )

        async with self._semaphore:
            task.status = TaskStatus.RUNNING
            logger.info("[%s] Task running", task.task_id)

            active = ActiveTask(
                task_id=task.task_id,
                prompt=prompt,
                start_time=time.monotonic(),
            )
            if conv_id:
                self._active_tasks[conv_id] = active

            try:
                result = await self.executor.execute(
                    task.task_id, task.prompt, task.workspace,
                    session_id, model or None, mode or None,
                    on_progress=active.append,
                )
            finally:
                self._active_tasks.pop(conv_id, None)

        if result.session_id and conv_id:
            self._sessions[conv_id] = result.session_id
            self._turns[conv_id] = self._turns.get(conv_id, 0) + 1
            self._save_state()

        self._store(result)

        if self._reply_callback:
            try:
                await self._reply_callback(result, reply_ctx)
            except Exception:
                logger.exception("[%s] Failed to deliver reply", result.task_id)

        return result

    def set_reply_callback(self, callback: _ReplyCallback) -> None:
        self._reply_callback = callback

    def get_result(self, task_id: str) -> TaskResult | None:
        return self._history.get(task_id)

    # -- internals -----------------------------------------------------------

    def _store(self, result: TaskResult) -> None:
        self._history[result.task_id] = result
        while len(self._history) > _MAX_HISTORY:
            self._history.popitem(last=False)


# Type alias for the reply callback used by platform adapters
from typing import Awaitable, Callable

_ReplyCallback = Callable[[TaskResult, ReplyContext], Awaitable[None]]
