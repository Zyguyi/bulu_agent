from __future__ import annotations

import asyncio
import logging

import dingtalk_stream
from dingtalk_stream import AckMessage, CallbackMessage, ChatbotMessage, ChatbotHandler

from bulu.config import DingTalkConfig
from bulu.executor.task_manager import TaskManager
from bulu.models.schemas import PlatformType, ReplyContext, TaskResult
from bulu.platforms.base import PlatformAdapter

logger = logging.getLogger(__name__)


class DingTalkAdapter(PlatformAdapter):
    """DingTalk robot using Stream Mode (WebSocket, no public URL needed)."""

    def __init__(self, config: DingTalkConfig, task_manager: TaskManager) -> None:
        super().__init__(task_manager)
        self.config = config
        self._client: dingtalk_stream.DingTalkStreamClient | None = None

    def setup(self) -> None:
        """Build the stream client and register the handler (call before start)."""
        credential = dingtalk_stream.Credential(
            self.config.client_id, self.config.client_secret
        )
        self._client = dingtalk_stream.DingTalkStreamClient(credential)

        handler = _MessageHandler(self.task_manager)
        self._client.register_callback_handler(
            ChatbotMessage.TOPIC, handler
        )

    async def start(self) -> None:
        """Start the stream client in the current thread (blocking)."""
        self.setup()
        logger.info("DingTalk stream client starting …")
        self._client.start_forever()

    def _client_start(self) -> None:
        """Blocking entry-point for use with run_in_executor."""
        self.setup()
        logger.info("DingTalk stream client starting (threaded) …")
        self._client.start_forever()

    async def send_reply(self, result: TaskResult, ctx: ReplyContext) -> None:
        """Reply is handled inline inside _MessageHandler.process."""


class _MessageHandler(ChatbotHandler):
    """Handles incoming DingTalk chatbot messages."""

    def __init__(self, task_manager: TaskManager) -> None:
        super().__init__()
        self.task_manager = task_manager

    async def process(self, callback: CallbackMessage):
        incoming = ChatbotMessage.from_dict(callback.data)
        text = (incoming.text.content or "").strip()

        if not text:
            self.reply_text("Please send a task description.", incoming)
            return AckMessage.STATUS_OK, "OK"

        sender_id = incoming.sender_id or ""
        sender_nick = incoming.sender_nick or ""
        conversation_id = incoming.conversation_id or ""

        logger.info(
            "DingTalk message from %s (%s): %.80s…",
            sender_nick, sender_id, text,
        )

        self.reply_text(
            f"Got it! Your task is queued. I'll reply when it's done.",
            incoming,
        )

        reply_ctx = ReplyContext(
            platform=PlatformType.DINGTALK,
            conversation_id=conversation_id,
            sender_id=sender_id,
            dingtalk_incoming_message=incoming,
        )

        result = await self.task_manager.submit(text, reply_ctx)

        reply_text = PlatformAdapter.format_reply(result)
        self.reply_text(reply_text, incoming)

        return AckMessage.STATUS_OK, "OK"
