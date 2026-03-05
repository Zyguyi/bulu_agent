from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import threading

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    CreateMessageReactionRequest,
    CreateMessageReactionRequestBody,
    CreateMessageRequest,
    CreateMessageRequestBody,
    DeleteMessageReactionRequest,
    Emoji,
    P2ImMessageReceiveV1,
)
from lark_oapi.event.dispatcher_handler import EventDispatcherHandler
from lark_oapi.ws import Client as WsClient

from bulu.config import FeiShuConfig
from bulu.executor.cursor_agent import _find_agent_cli
from bulu.executor.task_manager import TaskManager
from bulu.models.schemas import PlatformType, ReplyContext, TaskResult
from bulu.platforms.base import PlatformAdapter

logger = logging.getLogger(__name__)

PROCESSING_EMOJI = "OnIt"

HELP_TEXT = """Available commands:

/model <name>  — Switch the AI model for this chat
/models        — List all available models
/mode <plan|ask|agent>  — Switch execution mode
  • plan = read-only analysis, no edits
  • ask  = Q&A / explanations only
  • agent = full agent (default)
/progress          — Check running task progress
/rule add <text>  — Add a persistent rule (survives resets)
/rule list        — Show all rules
/rule del <num>   — Delete a rule by number
/rule clear       — Delete all rules
/reset            — Start a new conversation (clear memory)
/status           — Show current session info
/help             — Show this help message

Rules are injected into every new session automatically.
Example: /rule add 请叫我布雷"""


class FeiShuAdapter(PlatformAdapter):
    """FeiShu (Lark) robot using WebSocket long connection (no public URL needed)."""

    def __init__(self, config: FeiShuConfig, task_manager: TaskManager) -> None:
        super().__init__(task_manager)
        self.config = config
        self._lark_client = lark.Client.builder() \
            .app_id(config.app_id) \
            .app_secret(config.app_secret) \
            .build()
        self._ws_client: WsClient | None = None

    def _build_ws_client(self) -> WsClient:
        handler = EventDispatcherHandler.builder("", "") \
            .register_p2_im_message_receive_v1(self._on_message) \
            .register_p2_im_message_reaction_deleted_v1(lambda _: None) \
            .register_p2_im_message_reaction_created_v1(lambda _: None) \
            .register_p2_im_message_message_read_v1(lambda _: None) \
            .build()

        return WsClient(
            app_id=self.config.app_id,
            app_secret=self.config.app_secret,
            event_handler=handler,
            log_level=lark.LogLevel.INFO,
        )

    def _client_start(self) -> None:
        """Blocking entry-point meant for a dedicated thread."""
        import lark_oapi.ws.client as _ws_mod

        new_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(new_loop)
        _ws_mod.loop = new_loop

        self._ws_client = self._build_ws_client()
        logger.info("FeiShu WebSocket client starting (threaded) …")
        self._ws_client.start()

    async def start(self) -> None:
        self._ws_client = self._build_ws_client()
        logger.info("FeiShu WebSocket client starting …")
        self._ws_client.start()

    async def send_reply(self, result: TaskResult, ctx: ReplyContext) -> None:
        text = self.format_reply(result)
        if len(text) > 4000:
            text = text[:3960] + "\n\n… (truncated)"
        self._send_text(text, ctx)

    # -- slash commands ------------------------------------------------------

    def _handle_command(self, text: str, reply_ctx: ReplyContext) -> bool:
        """Handle /commands. Returns True if the text was a command."""
        stripped = text.strip()
        if not stripped.startswith("/"):
            return False

        parts = stripped.split(None, 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        conv_id = reply_ctx.conversation_id

        if cmd == "/help":
            self._send_text(HELP_TEXT, reply_ctx)
            return True

        if cmd == "/models":
            threading.Thread(
                target=self._cmd_list_models, args=(reply_ctx,), daemon=True
            ).start()
            return True

        if cmd == "/model":
            if not arg:
                current = self.task_manager.get_model(conv_id) or "(default)"
                self._send_text(f"Current model: {current}\nUsage: /model <name>\nSend /models to see the full list.", reply_ctx)
            else:
                self.task_manager.set_model(conv_id, arg)
                self._send_text(f"Model switched to: {arg}", reply_ctx)
            return True

        if cmd == "/mode":
            if not arg:
                current = self.task_manager.get_mode(conv_id) or "agent"
                self._send_text(f"Current mode: {current}\nUsage: /mode <plan|ask|agent>", reply_ctx)
            elif arg.lower() in ("plan", "ask"):
                self.task_manager.set_mode(conv_id, arg.lower())
                self._send_text(f"Mode switched to: {arg.lower()}", reply_ctx)
            elif arg.lower() == "agent":
                self.task_manager.set_mode(conv_id, "")
                self._send_text("Mode switched to: agent (full access)", reply_ctx)
            else:
                self._send_text("Invalid mode. Choose from: plan, ask, agent", reply_ctx)
            return True

        if cmd == "/progress":
            progress = self.task_manager.get_progress(conv_id)
            if progress:
                self._send_text(progress, reply_ctx)
            else:
                self._send_text("No task running in this chat.", reply_ctx)
            return True

        if cmd == "/rule":
            return self._handle_rule_command(arg, conv_id, reply_ctx)

        if cmd == "/reset":
            self.task_manager.reset_session(conv_id)
            self._send_text("Conversation reset. Next message starts a fresh session.", reply_ctx)
            return True

        if cmd == "/status":
            model = self.task_manager.get_model(conv_id) or "(default)"
            mode = self.task_manager.get_mode(conv_id) or "agent"
            turns, max_turns = self.task_manager.get_session_info(conv_id)
            rules_count = len(self.task_manager.list_rules(conv_id))
            self._send_text(
                f"Model: {model}\nMode: {mode}\nTurns: {turns}/{max_turns}\nRules: {rules_count}",
                reply_ctx,
            )
            return True

        self._send_text(f"Unknown command: {cmd}\nSend /help to see available commands.", reply_ctx)
        return True

    def _handle_rule_command(self, arg: str, conv_id: str, reply_ctx: ReplyContext) -> bool:
        parts = arg.split(None, 1)
        sub = parts[0].lower() if parts else ""
        sub_arg = parts[1].strip() if len(parts) > 1 else ""

        if sub == "add" and sub_arg:
            idx = self.task_manager.add_rule(conv_id, sub_arg)
            self._send_text(f"Rule #{idx} added: {sub_arg}", reply_ctx)
        elif sub == "list":
            rules = self.task_manager.list_rules(conv_id)
            if rules:
                lines = [f"  {i+1}. {r}" for i, r in enumerate(rules)]
                self._send_text("Current rules:\n" + "\n".join(lines), reply_ctx)
            else:
                self._send_text("No rules set. Use /rule add <text> to add one.", reply_ctx)
        elif sub == "del" and sub_arg.isdigit():
            removed = self.task_manager.del_rule(conv_id, int(sub_arg) - 1)
            if removed:
                self._send_text(f"Deleted: {removed}", reply_ctx)
            else:
                self._send_text("Invalid rule number. Use /rule list to see all rules.", reply_ctx)
        elif sub == "clear":
            count = self.task_manager.clear_rules(conv_id)
            self._send_text(f"Cleared {count} rule(s).", reply_ctx)
        else:
            self._send_text("Usage:\n/rule add <text>\n/rule list\n/rule del <number>\n/rule clear", reply_ctx)
        return True

    def _cmd_list_models(self, reply_ctx: ReplyContext) -> None:
        """Fetch model list from the agent CLI and send it back."""
        try:
            agent_bin = _find_agent_cli()
            result = subprocess.run(
                [agent_bin, "models"],
                capture_output=True, text=True, timeout=30,
            )
            raw = result.stdout.strip()
            # Strip ANSI escape codes
            import re
            clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", raw)
            lines = [ln for ln in clean.splitlines() if ln.strip()]
            self._send_text("\n".join(lines), reply_ctx)
        except Exception:
            logger.exception("Failed to list models")
            self._send_text("[Error] Failed to retrieve model list.", reply_ctx)

    # -- reactions -----------------------------------------------------------

    def _add_reaction(self, message_id: str) -> str | None:
        """Add a processing emoji to the user's message. Returns reaction_id."""
        request = CreateMessageReactionRequest.builder() \
            .message_id(message_id) \
            .request_body(
                CreateMessageReactionRequestBody.builder()
                .reaction_type(Emoji.builder().emoji_type(PROCESSING_EMOJI).build())
                .build()
            ) \
            .build()

        response = self._lark_client.im.v1.message_reaction.create(request)
        if response.success() and response.data:
            return response.data.reaction_id
        logger.debug("Failed to add reaction: code=%s msg=%s", response.code, response.msg)
        return None

    def _remove_reaction(self, message_id: str, reaction_id: str) -> None:
        """Remove the processing emoji from the user's message."""
        request = DeleteMessageReactionRequest.builder() \
            .message_id(message_id) \
            .reaction_id(reaction_id) \
            .build()

        response = self._lark_client.im.v1.message_reaction.delete(request)
        if not response.success():
            logger.debug("Failed to remove reaction: code=%s msg=%s", response.code, response.msg)

    # -- messaging -----------------------------------------------------------

    def _send_text(self, text: str, reply_ctx: ReplyContext) -> None:
        """Synchronously send a text message (safe to call from any thread)."""
        content = json.dumps({"text": text})
        receive_id = reply_ctx.feishu_chat_id or reply_ctx.feishu_open_id
        receive_id_type = "chat_id" if reply_ctx.feishu_chat_id else "open_id"

        request = CreateMessageRequest.builder() \
            .receive_id_type(receive_id_type) \
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(receive_id)
                .msg_type("text")
                .content(content)
                .build()
            ) \
            .build()

        response = self._lark_client.im.v1.message.create(request)
        if not response.success():
            logger.error("FeiShu send failed: code=%s msg=%s", response.code, response.msg)

    # -- event handler -------------------------------------------------------

    def _on_message(self, data: P2ImMessageReceiveV1) -> None:
        """Called by the SDK when a message is received (runs in SDK thread)."""
        msg = data.event.message
        sender = data.event.sender

        if msg.message_type != "text":
            logger.debug("Ignoring non-text FeiShu message type: %s", msg.message_type)
            return

        try:
            text = json.loads(msg.content).get("text", "").strip()
        except (json.JSONDecodeError, TypeError):
            text = ""

        if not text:
            return

        open_id = sender.sender_id.open_id if sender and sender.sender_id else ""
        chat_id = msg.chat_id or ""
        message_id = msg.message_id or ""

        logger.info("FeiShu message from %s in %s: %.80s…", open_id, chat_id, text)

        reply_ctx = ReplyContext(
            platform=PlatformType.FEISHU,
            conversation_id=chat_id,
            sender_id=open_id,
            feishu_chat_id=chat_id,
            feishu_open_id=open_id,
            feishu_message_id=message_id,
        )

        if self._handle_command(text, reply_ctx):
            return

        threading.Thread(
            target=self._process_task,
            args=(text, reply_ctx),
            daemon=True,
        ).start()

    def _process_task(self, text: str, reply_ctx: ReplyContext) -> None:
        """Run in a dedicated thread to avoid blocking the SDK event loop."""
        conv_id = reply_ctx.conversation_id
        message_id = reply_ctx.feishu_message_id

        if conv_id and self.task_manager.has_active_task(conv_id):
            progress = self.task_manager.get_progress(conv_id) or ""
            self._send_text(
                f"Previous task still running — your message is queued.\n"
                f"Send /progress to check status.\n\n{progress}",
                reply_ctx,
            )

        reaction_id = self._add_reaction(message_id) if message_id else None

        loop = asyncio.new_event_loop()
        try:
            result = loop.run_until_complete(
                self.task_manager.submit(text, reply_ctx)
            )
            loop.run_until_complete(self.send_reply(result, reply_ctx))
        except Exception:
            logger.exception("FeiShu task processing failed")
            self._send_text("[Error] Task processing failed unexpectedly.", reply_ctx)
        finally:
            if message_id and reaction_id:
                self._remove_reaction(message_id, reaction_id)
            loop.close()
