from __future__ import annotations

import enum
import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class TaskStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PlatformType(str, enum.Enum):
    DINGTALK = "dingtalk"
    WECHAT_WORK = "wechat_work"
    FEISHU = "feishu"


class IncomingMessage(BaseModel):
    """Normalized message received from any platform."""

    platform: PlatformType
    sender_id: str
    sender_name: str = ""
    content: str
    conversation_id: str = ""
    raw: dict = Field(default_factory=dict)


class TaskRequest(BaseModel):
    """A coding task to be executed by the Cursor agent."""

    task_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    prompt: str
    workspace: str | None = None
    created_at: datetime = Field(default_factory=datetime.now)
    status: TaskStatus = TaskStatus.PENDING


class TaskResult(BaseModel):
    """Result returned after Cursor agent execution."""

    task_id: str
    status: TaskStatus
    output: str = ""
    error: str = ""
    elapsed_seconds: float = 0.0
    session_id: str = ""


class ReplyContext(BaseModel):
    """Everything needed to route a reply back to the originating platform."""

    platform: PlatformType
    conversation_id: str = ""
    sender_id: str = ""
    # DingTalk-specific: the incoming callback message for reply_text
    dingtalk_incoming_message: object | None = Field(default=None, exclude=True)
    # WeChat Work-specific
    wechat_user_id: str = ""
    # FeiShu-specific
    feishu_chat_id: str = ""
    feishu_open_id: str = ""
    feishu_message_id: str = ""
