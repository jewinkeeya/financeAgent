from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from keeya_skills.ingestion.ocr_provider import (
    ANTHROPIC_MODEL_ENV,
    ANTHROPIC_PROVIDER,
    DEFAULT_ANTHROPIC_MODEL,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_TIMEOUT_SECONDS,
    DISABLED_PROVIDER,
    ERROR_PROVIDER,
    FAKE_NULL_PROVIDER,
    FAKE_SUCCESS_PROVIDER,
    GEMINI_MODEL_ENV,
    GEMINI_PROVIDER,
    INVALID_JSON_PROVIDER,
    LEGACY_GEMINI_MODEL_ENV,
    LEGACY_PROVIDER_ENV,
    PROVIDER_ENV,
    PROVIDER_INVALID_JSON,
    PROVIDER_UNAVAILABLE,
    TIMEOUT_ENV,
    TIMEOUT_PROVIDER,
)

MAX_PROVIDER_TIMEOUT_SECONDS = 45.0
MAX_PROVIDER_RETRY_ATTEMPTS = 3
QUOTA_BACKOFF_SECONDS = (2.0, 4.0, 8.0)


@dataclass(frozen=True, slots=True)
class _ProviderConfig:
    provider: str
    model: str
    api_key: str
    timeout_seconds: float


class _ProviderCallError(RuntimeError):
    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        raw_response_excerpt: str | None = None,
        http_status: int | None = None,
        retry_count: int = 0,
        last_attempt_at_iso: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.raw_response_excerpt = raw_response_excerpt
        self.http_status = http_status
        self.retry_count = retry_count
        self.last_attempt_at_iso = last_attempt_at_iso


def _provider_name(environ: Mapping[str, str]) -> str:
    provider = _env_value(environ, PROVIDER_ENV) or _env_value(environ, LEGACY_PROVIDER_ENV)
    if provider is None:
        return DISABLED_PROVIDER
    normalized_provider = provider.casefold()
    if normalized_provider in {
        DISABLED_PROVIDER,
        GEMINI_PROVIDER,
        ANTHROPIC_PROVIDER,
        FAKE_SUCCESS_PROVIDER,
        FAKE_NULL_PROVIDER,
        ERROR_PROVIDER,
        TIMEOUT_PROVIDER,
        INVALID_JSON_PROVIDER,
    }:
        return normalized_provider
    return normalized_provider


def _provider_config(provider: str, environ: Mapping[str, str]) -> _ProviderConfig:
    if provider == GEMINI_PROVIDER:
        api_key = _env_value(environ, "GOOGLE_API_KEY") or _env_value(environ, "GEMINI_API_KEY")
        if api_key is None:
            raise _ProviderCallError(
                PROVIDER_UNAVAILABLE,
                "GOOGLE_API_KEY or GEMINI_API_KEY is required for Gemini invoice OCR.",
                raw_response_excerpt="missing_gemini_api_key",
            )
        return _ProviderConfig(
            provider=GEMINI_PROVIDER,
            model=(
                _env_value(environ, GEMINI_MODEL_ENV)
                or _env_value(environ, LEGACY_GEMINI_MODEL_ENV)
                or DEFAULT_GEMINI_MODEL
            ),
            api_key=api_key,
            timeout_seconds=_timeout_seconds(environ),
        )
    if provider == ANTHROPIC_PROVIDER:
        api_key = _env_value(environ, "ANTHROPIC_API_KEY")
        if api_key is None:
            raise _ProviderCallError(
                PROVIDER_UNAVAILABLE,
                "ANTHROPIC_API_KEY is required for Anthropic invoice OCR.",
                raw_response_excerpt="missing_anthropic_api_key",
            )
        return _ProviderConfig(
            provider=ANTHROPIC_PROVIDER,
            model=_env_value(environ, ANTHROPIC_MODEL_ENV) or DEFAULT_ANTHROPIC_MODEL,
            api_key=api_key,
            timeout_seconds=_timeout_seconds(environ),
        )
    raise _ProviderCallError(
        PROVIDER_INVALID_JSON,
        f"Unsupported invoice OCR provider: {provider}.",
        raw_response_excerpt=f"unsupported_provider:{provider}",
    )


def _resolve_source_path(source_file_path: str | Path | None) -> Path | None:
    if source_file_path is None:
        return None
    path = Path(source_file_path)
    return path if path.is_file() else None


def _model_for_provider(provider: str) -> str | None:
    if provider == GEMINI_PROVIDER:
        return (
            _env_value(os.environ, GEMINI_MODEL_ENV)
            or _env_value(os.environ, LEGACY_GEMINI_MODEL_ENV)
            or DEFAULT_GEMINI_MODEL
        )
    if provider == ANTHROPIC_PROVIDER:
        return _env_value(os.environ, ANTHROPIC_MODEL_ENV) or DEFAULT_ANTHROPIC_MODEL
    if provider in {FAKE_SUCCESS_PROVIDER, FAKE_NULL_PROVIDER}:
        return "fake-invoice-vision"
    return None


def _timeout_seconds(environ: Mapping[str, str]) -> float:
    raw_value = _env_value(environ, TIMEOUT_ENV)
    if raw_value is None:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        timeout = float(raw_value)
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS
    # 中文注释：invoice OCR 仍尊重既有 env timeout，但 PRD08 要求单次凭证
    # OCR 不超过 45 秒硬边界。这里仅对 invoice provider 配置做上限钳制，
    # 不改变 bank statement provider、provider profile、model 或 prompt 引用。
    return min(timeout, MAX_PROVIDER_TIMEOUT_SECONDS) if timeout > 0 else DEFAULT_TIMEOUT_SECONDS


def _mime_type_from_path(path: Path) -> str:
    suffix = path.suffix.casefold()
    if suffix == ".pdf":
        return "application/pdf"
    if suffix in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if suffix == ".png":
        return "image/png"
    return "application/octet-stream"


def _env_value(environ: Mapping[str, str], key: str) -> str | None:
    value = environ.get(key)
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


ProviderCallError = _ProviderCallError
ProviderConfig = _ProviderConfig
provider_name = _provider_name
provider_config = _provider_config
resolve_source_path = _resolve_source_path
model_for_provider = _model_for_provider
timeout_seconds = _timeout_seconds
mime_type_from_path = _mime_type_from_path
