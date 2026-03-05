from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict
from pathlib import Path

from bulu.config import CursorConfig
from bulu.executor.cursor_agent import CursorAgentExecutor
from bulu.models.schemas import ReplyContext, TaskRequest, TaskResult, TaskStatus

logger = logging.getLogger(__name__)

_MAX_HISTORY = 200
_STATE_FILE = Path("data/state.json")


class TaskManager:
    """Async task queue that serializes Cursor agent execution.

    Only *max_concurrency* tasks run at once (default 1) because each
    Cursor agent invocation is heavy. Incoming requests are queued and
    processed in FIFO order.

    Conversation state (session IDs, model/mode overrides) is persisted
    to ``data/state.json`` so it survives service restarts.
    """

    def __init__(self, config: CursorConfig, max_concurrency: int = 1) -> None:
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
            result = await self.executor.execute(
                task.task_id, task.prompt, task.workspace,
                session_id, model or None, mode or None,
            )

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
