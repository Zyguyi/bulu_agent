from __future__ import annotations

import logging
import os
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

_DEFAULT_CONFIG_PATH = Path("config.yaml")


class CursorConfig(BaseModel):
    api_key: str = ""
    workspace: str = ""
    timeout_seconds: int = 300
    model: str = ""
    max_session_turns: int = 20
    prompt_prefix: str = "Be concise. Reply in the same language as the user. Keep responses under 300 words unless the task specifically requires more detail."


class DingTalkConfig(BaseModel):
    enabled: bool = False
    client_id: str = ""
    client_secret: str = ""


class WeChatWorkConfig(BaseModel):
    enabled: bool = False
    corp_id: str = ""
    agent_id: int = 0
    secret: str = ""
    token: str = ""
    encoding_aes_key: str = ""


class FeiShuConfig(BaseModel):
    enabled: bool = False
    app_id: str = ""
    app_secret: str = ""


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8080


class AppConfig(BaseModel):
    cursor: CursorConfig = Field(default_factory=CursorConfig)
    dingtalk: DingTalkConfig = Field(default_factory=DingTalkConfig)
    wechat_work: WeChatWorkConfig = Field(default_factory=WeChatWorkConfig)
    feishu: FeiShuConfig = Field(default_factory=FeiShuConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)


def load_config(path: str | Path | None = None) -> AppConfig:
    """Load configuration from YAML file with environment variable overrides."""

    config_path = Path(path) if path else _DEFAULT_CONFIG_PATH

    data: dict = {}
    if config_path.exists():
        with open(config_path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        logger.info("Loaded config from %s", config_path)
    else:
        logger.warning("Config file %s not found, using defaults + env vars", config_path)

    _apply_env_overrides(data)

    return AppConfig(**data)


def _apply_env_overrides(data: dict) -> None:
    """Override config values with environment variables when set."""

    env_map = {
        "CURSOR_API_KEY": ("cursor", "api_key"),
        "CURSOR_WORKSPACE": ("cursor", "workspace"),
        "DINGTALK_CLIENT_ID": ("dingtalk", "client_id"),
        "DINGTALK_CLIENT_SECRET": ("dingtalk", "client_secret"),
        "WECHAT_CORP_ID": ("wechat_work", "corp_id"),
        "WECHAT_SECRET": ("wechat_work", "secret"),
        "WECHAT_TOKEN": ("wechat_work", "token"),
        "WECHAT_ENCODING_AES_KEY": ("wechat_work", "encoding_aes_key"),
        "FEISHU_APP_ID": ("feishu", "app_id"),
        "FEISHU_APP_SECRET": ("feishu", "app_secret"),
    }
    for env_var, (section, key) in env_map.items():
        value = os.environ.get(env_var)
        if value is not None:
            data.setdefault(section, {})[key] = value
