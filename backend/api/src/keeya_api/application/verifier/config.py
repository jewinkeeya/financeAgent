from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_VERIFIER_PROVIDER = "anthropic_messages"
DEFAULT_VERIFIER_MODEL = "independent-verifier-model"
DEFAULT_VERIFIER_MODEL_FAMILY = "independent-verifier"
DEFAULT_VERIFIER_PROMPT_ID = "verification.ocr_high_risk"
DEFAULT_VERIFIER_PROMPT_VERSION = "2026-04-16.v1"
DEFAULT_VERIFIER_SCHEMA_VERSION = "verifier_agent_result.v1"
DEFAULT_VERIFIER_BASE_URL = "https://api.anthropic.com"
DEFAULT_GEMINI_VERIFIER_BASE_URL = "https://generativelanguage.googleapis.com"
DEFAULT_VERIFIER_TIMEOUT_SECONDS = 10.0
DEFAULT_VERIFIER_MAX_TOKENS = 900
DEFAULT_VERIFIER_PROVIDER_MODE = "live"
SUPPORTED_VERIFIER_PROVIDER_MODES = {"fake", "live"}


@dataclass(frozen=True, slots=True)
class VerifierProviderConfig:
    enabled: bool
    provider_name: str
    model: str
    model_family: str
    prompt_id: str
    prompt_version: str
    output_schema_version: str
    timeout_seconds: float
    max_tokens: int
    api_key: str | None
    base_url: str
    provider_mode: str = DEFAULT_VERIFIER_PROVIDER_MODE


def load_verifier_provider_config(
    env: Mapping[str, str] | None = None,
) -> VerifierProviderConfig:
    source = os.environ if env is None else env
    from .config_validation import (
        build_verifier_config_diagnostics,
        emit_verifier_config_warnings,
    )

    # AI 编辑注释：provider_mode 与 legacy key 的一致性诊断必须发生在
    # 首次 load config 时，而不是等到 provider factory 才发现。这样 API 启动、
    # worker 首次运行和 health endpoint 都复用同一语义：legacy key 只产生诊断，
    # 不能单独启用 live provider。
    diagnostics = build_verifier_config_diagnostics(source)
    emit_verifier_config_warnings(diagnostics)
    provider_name = _text_env(
        source.get("KEEYA_VERIFIER_PROVIDER"),
        DEFAULT_VERIFIER_PROVIDER,
    )
    provider_mode = diagnostics.provider_mode
    # 中文注释：VERIFIER_PROVIDER_MODE 是 Verifier provider 的运行模式开关。
    # 默认 live 满足本地业务闭环需要；显式设置 fake 才会关闭真实 provider。
    # 历史 KEEYA_VERIFIER_ENABLED 不再参与启停判断，避免同一环境出现双开关歧义。
    enabled = provider_mode == "live"
    return VerifierProviderConfig(
        provider_mode=provider_mode,
        enabled=enabled,
        provider_name=provider_name,
        model=_text_env(source.get("KEEYA_VERIFIER_MODEL"), DEFAULT_VERIFIER_MODEL),
        model_family=_text_env(
            source.get("KEEYA_VERIFIER_MODEL_FAMILY"),
            DEFAULT_VERIFIER_MODEL_FAMILY,
        ),
        prompt_id=_text_env(
            source.get("KEEYA_VERIFIER_PROMPT_ID"),
            DEFAULT_VERIFIER_PROMPT_ID,
        ),
        prompt_version=_text_env(
            source.get("KEEYA_VERIFIER_PROMPT_VERSION"),
            DEFAULT_VERIFIER_PROMPT_VERSION,
        ),
        output_schema_version=_text_env(
            source.get("KEEYA_VERIFIER_SCHEMA_VERSION"),
            DEFAULT_VERIFIER_SCHEMA_VERSION,
        ),
        timeout_seconds=_float_env(
            source.get("KEEYA_VERIFIER_TIMEOUT_SECONDS"),
            DEFAULT_VERIFIER_TIMEOUT_SECONDS,
        ),
        max_tokens=_int_env(
            source.get("KEEYA_VERIFIER_MAX_TOKENS"),
            DEFAULT_VERIFIER_MAX_TOKENS,
        ),
        api_key=_provider_api_key(source, provider_name=provider_name),
        base_url=_text_env(
            source.get("KEEYA_VERIFIER_BASE_URL"),
            _default_base_url_for_provider(provider_name),
        ),
    )


def _bool_env(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().casefold() in {"1", "true", "yes", "y", "on"}


def _provider_mode(value: str | None) -> str:
    normalized = _optional_text(value)
    if normalized is None:
        return DEFAULT_VERIFIER_PROVIDER_MODE
    lowered = normalized.casefold()
    if lowered in SUPPORTED_VERIFIER_PROVIDER_MODES:
        return lowered
    return DEFAULT_VERIFIER_PROVIDER_MODE


def _provider_api_key(source: Mapping[str, str], *, provider_name: str) -> str | None:
    explicit = _optional_text(source.get("KEEYA_VERIFIER_API_KEY"))
    if explicit is not None:
        return explicit
    normalized_provider = provider_name.strip().casefold()
    if normalized_provider in {"anthropic_messages", "generic_chat_model"}:
        anthropic_key = _optional_text(source.get("ANTHROPIC_API_KEY"))
        if anthropic_key is not None:
            return anthropic_key
    if normalized_provider in {"gemini", "google_gemini", "gemini_chat"}:
        return _optional_text(source.get("GEMINI_API_KEY")) or _optional_text(
            source.get("GOOGLE_API_KEY")
        )
    return None


def _default_base_url_for_provider(provider_name: str) -> str:
    normalized_provider = provider_name.strip().casefold()
    if normalized_provider in {"gemini", "google_gemini", "gemini_chat"}:
        # AI 编辑注释：Gemini live provider 走 Google Generative Language API，
        # 不能复用 Anthropic 默认域名；显式 env 仍可覆盖，便于代理或测试环境注入。
        return DEFAULT_GEMINI_VERIFIER_BASE_URL
    return DEFAULT_VERIFIER_BASE_URL


def _text_env(value: str | None, default: str) -> str:
    normalized = _optional_text(value)
    return normalized if normalized is not None else default


def _optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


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
