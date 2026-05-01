from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_AGENT_PROVIDER = "anthropic_messages"
DEFAULT_AGENT_MODEL = "claude-sonnet-4-5"
DEFAULT_AGENT_MODEL_FAMILY = "claude"
DEFAULT_AGENT_BASE_URL = "https://api.anthropic.com"

_PLACEHOLDER_MARKERS = (
    "真实",
    "替换",
    "placeholder",
    "change-me",
    "changeme",
    "your-api-key",
)


@dataclass(frozen=True, slots=True)
class AgentProviderConfig:
    provider_name: str
    model: str
    model_family: str
    api_key: str | None
    base_url: str
    provider_available: bool


def load_agent_provider_config(
    env: Mapping[str, str] | None = None,
) -> AgentProviderConfig:
    source = os.environ if env is None else env
    api_key = _optional_secret(source.get("KEEYA_AGENT_API_KEY"))

    # 这是主 Agent 的 provider 配置入口，只读取 KEEYA_AGENT_*。
    # 它不会 fallback 到 ANTHROPIC_API_KEY 或 Claude Code CLI/App 的环境变量，
    # 避免后台服务误用开发者个人工具凭证；当前也不在配置加载阶段发起外部请求。
    return AgentProviderConfig(
        provider_name=_text_env(source.get("KEEYA_AGENT_PROVIDER"), DEFAULT_AGENT_PROVIDER),
        model=_text_env(source.get("KEEYA_AGENT_MODEL"), DEFAULT_AGENT_MODEL),
        model_family=_text_env(
            source.get("KEEYA_AGENT_MODEL_FAMILY"),
            DEFAULT_AGENT_MODEL_FAMILY,
        ),
        api_key=api_key,
        base_url=_text_env(source.get("KEEYA_AGENT_BASE_URL"), DEFAULT_AGENT_BASE_URL),
        provider_available=api_key is not None,
    )


def _text_env(value: str | None, default: str) -> str:
    normalized = _optional_text(value)
    return normalized if normalized is not None else default


def _optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _optional_secret(value: str | None) -> str | None:
    normalized = _optional_text(value)
    if normalized is None:
        return None
    folded = normalized.casefold()
    if any(marker in folded for marker in _PLACEHOLDER_MARKERS):
        return None
    return normalized
