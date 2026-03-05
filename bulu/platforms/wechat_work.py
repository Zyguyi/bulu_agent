from __future__ import annotations

import asyncio
import logging

import httpx
from fastapi import APIRouter, Query, Request, Response
from wechatpy.enterprise import WeChatClient
from wechatpy.enterprise.crypto import WeChatCrypto
from wechatpy.enterprise.exceptions import InvalidCorpIdException
from wechatpy.enterprise.messages import TextMessage
from wechatpy.exceptions import InvalidSignatureException
from wechatpy.enterprise import parse_message

from bulu.config import WeChatWorkConfig
from bulu.executor.task_manager import TaskManager
from bulu.models.schemas import PlatformType, ReplyContext, TaskResult
from bulu.platforms.base import PlatformAdapter

logger = logging.getLogger(__name__)


class WeChatWorkAdapter(PlatformAdapter):
    """WeChat Work application adapter using HTTP callback + API replies."""

    def __init__(self, config: WeChatWorkConfig, task_manager: TaskManager) -> None:
        super().__init__(task_manager)
        self.config = config
        self.crypto = WeChatCrypto(
            config.token, config.encoding_aes_key, config.corp_id
        )
        self.client = WeChatClient(config.corp_id, config.secret)
        self.router = self._build_router()

    async def start(self) -> None:
        logger.info("WeChat Work adapter ready (HTTP callback via FastAPI router)")

    async def send_reply(self, result: TaskResult, ctx: ReplyContext) -> None:
        text = self.format_reply(result)
        # WeChat Work text messages have a 2048-char limit
        if len(text) > 2000:
            text = text[:1960] + "\n\n… (truncated)"
        try:
            self.client.message.send_text(
                agent_id=self.config.agent_id,
                user_ids=ctx.wechat_user_id,
                content=text,
            )
            logger.info("WeChat Work reply sent to %s", ctx.wechat_user_id)
        except Exception:
            logger.exception("Failed to send WeChat Work reply")

    # -- FastAPI router ------------------------------------------------------

    def _build_router(self) -> APIRouter:
        router = APIRouter(prefix="/wechat", tags=["wechat_work"])

        @router.get("/callback")
        async def verify(
            msg_signature: str = Query(...),
            timestamp: str = Query(...),
            nonce: str = Query(...),
            echostr: str = Query(...),
        ):
            """WeChat Work URL verification handshake."""
            try:
                echo = self.crypto.check_signature(
                    msg_signature, timestamp, nonce, echostr
                )
                return Response(content=echo, media_type="text/plain")
            except InvalidSignatureException:
                logger.warning("WeChat Work signature verification failed")
                return Response(content="Invalid signature", status_code=403)

        @router.post("/callback")
        async def receive(
            request: Request,
            msg_signature: str = Query(...),
            timestamp: str = Query(...),
            nonce: str = Query(...),
        ):
            """Receive and process incoming WeChat Work messages."""
            body = await request.body()
            try:
                decrypted_xml = self.crypto.decrypt_message(
                    body, msg_signature, timestamp, nonce
                )
            except (InvalidSignatureException, InvalidCorpIdException):
                logger.warning("WeChat Work decryption failed")
                return Response(content="error", status_code=403)

            msg = parse_message(decrypted_xml)
            if not isinstance(msg, TextMessage):
                logger.debug("Ignoring non-text message type: %s", msg.type)
                return Response(content="success")

            text = msg.content.strip()
            user_id = msg.source  # sender's WeChat Work user id

            logger.info("WeChat Work message from %s: %.80s…", user_id, text)

            reply_ctx = ReplyContext(
                platform=PlatformType.WECHAT_WORK,
                sender_id=user_id,
                wechat_user_id=user_id,
            )

            asyncio.create_task(self._handle_task(text, reply_ctx))

            return Response(content="success")

        return router

    async def _handle_task(self, text: str, reply_ctx: ReplyContext) -> None:
        """Background coroutine: submit task and reply when done."""
        result = await self.task_manager.submit(text, reply_ctx)
        await self.send_reply(result, reply_ctx)
