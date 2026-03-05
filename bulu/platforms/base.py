from __future__ import annotations

import abc
import logging

from bulu.executor.cursor_agent import CursorAgentExecutor
from bulu.executor.task_manager import TaskManager
from bulu.models.schemas import ReplyContext, TaskResult

logger = logging.getLogger(__name__)


class PlatformAdapter(abc.ABC):
    """Base class for messaging platform adapters."""

    def __init__(self, task_manager: TaskManager) -> None:
        self.task_manager = task_manager

    @abc.abstractmethod
    async def start(self) -> None:
        """Start listening for messages from the platform."""

    @abc.abstractmethod
    async def send_reply(self, result: TaskResult, ctx: ReplyContext) -> None:
        """Send the task result back to the platform conversation."""

    @staticmethod
    def format_reply(result: TaskResult) -> str:
        if result.status.value == "completed":
            return CursorAgentExecutor.truncate(result.output)
        else:
            return f"[Error] {result.error}"
