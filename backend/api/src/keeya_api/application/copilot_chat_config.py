"""Main chat runtime provider configuration helpers."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from keeya_api.application.agent_config import load_agent_provider_config

DEFAULT_COPILOT_CHAT_TIMEOUT_SECONDS = 15.0
DEFAULT_COPILOT_CHAT_MAX_TOKENS = 900


@dataclass(frozen=True, slots=True)
class CopilotChatProviderConfig:
    """Immutable runtime configuration for the Main Chat model adapter."""

    enabled: bool
    provider_name: str
    model: str
    model_family: str
    timeout_seconds: float
    max_tokens: int
    api_key: str | None
    base_url: str


def load_copilot_chat_provider_config(
    env: Mapping[str, str] | None = None,
) -> CopilotChatProviderConfig:
    """Load Main Chat provider configuration from environment variables.

    中文注释：主聊天 provider 不再维护独立的 Copilot 专用身份配置，
    而是复用 Main Agent 的 KEEYA_AGENT_* 作为唯一真相源。这里有三条边界：
    1. KEEYA_COPILOT_CHAT_ENABLED 不参与 enablement，完整可用的 Main Agent
       provider 配置即可触发普通聊天模型调用；
    2. KEEYA_COPILOT_CHAT_PROVIDER/MODEL/API_KEY/BASE_URL 不再作为别名读取，
       避免新旧配置冲突时误用旧凭证或旧端点；
    3. 暂时保留 legacy timeout/max_tokens 仅作网络调优，不承载 provider 身份。
       后续清理可把它们重命名到 KEEYA_AGENT_*，但本任务不新增第三套配置。
    """

    source = os.environ if env is None else env
    agent_config = load_agent_provider_config(source)
    return CopilotChatProviderConfig(
        enabled=agent_config.provider_available,
        provider_name=agent_config.provider_name,
        model=agent_config.model,
        model_family=agent_config.model_family,
        timeout_seconds=_float_env(
            source.get("KEEYA_COPILOT_CHAT_TIMEOUT_SECONDS"),
            DEFAULT_COPILOT_CHAT_TIMEOUT_SECONDS,
        ),
        max_tokens=_int_env(
            source.get("KEEYA_COPILOT_CHAT_MAX_TOKENS"),
            DEFAULT_COPILOT_CHAT_MAX_TOKENS,
        ),
        api_key=agent_config.api_key,
        base_url=agent_config.base_url,
    )


def _float_env(value: str | None, default: float) -> float:
    if value is None or value.strip() == "":
        return default
    try:
        parsed = float(value)
    except ValueError:
        return default
    return parsed if parsed > 0 else default


def _int_env(value: str | None, default: int) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        parsed = int(value)
    except ValueError:
        return default
    return parsed if parsed > 0 else default
