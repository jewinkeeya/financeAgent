from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol

from keeya_skills.context import SkillContext

PROMPT_REF = "backend/prompts/tasks/ingestion/parse_invoice_document.md"
UNKNOWN_PROMPT_VERSION = "unknown"

PROVIDER_ENV = "KEEYA_INVOICE_OCR_PROVIDER"
GEMINI_MODEL_ENV = "KEEYA_INVOICE_OCR_GEMINI_MODEL"
ANTHROPIC_MODEL_ENV = "KEEYA_INVOICE_OCR_ANTHROPIC_MODEL"
TIMEOUT_ENV = "KEEYA_INVOICE_OCR_TIMEOUT_SECONDS"
LEGACY_PROVIDER_ENV = "OCR_PROVIDER"
LEGACY_GEMINI_MODEL_ENV = "OCR_GEMINI_MODEL"

DISABLED_PROVIDER = "disabled"
GEMINI_PROVIDER = "gemini"
ANTHROPIC_PROVIDER = "anthropic"
FAKE_SUCCESS_PROVIDER = "fake_success"
FAKE_NULL_PROVIDER = "fake_null"
ERROR_PROVIDER = "error"
TIMEOUT_PROVIDER = "timeout"
INVALID_JSON_PROVIDER = "invalid_json"

DEFAULT_GEMINI_MODEL = "gemini-1.5-flash"
DEFAULT_ANTHROPIC_MODEL = "claude-3-5-sonnet-latest"
DEFAULT_TIMEOUT_SECONDS = 30.0

GEMINI_DEFAULT_MODEL = DEFAULT_GEMINI_MODEL


class OcrProviderReasonCode(str, Enum):
    PROVIDER_DISABLED = "provider_disabled"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_TIMEOUT = "provider_timeout"
    PROVIDER_INVALID_JSON = "provider_invalid_json"
    PROVIDER_QUOTA = "provider_quota"


PROVIDER_DISABLED = OcrProviderReasonCode.PROVIDER_DISABLED.value
PROVIDER_UNAVAILABLE = OcrProviderReasonCode.PROVIDER_UNAVAILABLE.value
PROVIDER_TIMEOUT = OcrProviderReasonCode.PROVIDER_TIMEOUT.value
PROVIDER_INVALID_JSON = OcrProviderReasonCode.PROVIDER_INVALID_JSON.value
PROVIDER_QUOTA = OcrProviderReasonCode.PROVIDER_QUOTA.value


@dataclass(frozen=True, slots=True)
class OcrProviderTrace:
    provider_name: str
    model_name: str | None
    prompt_ref: str
    prompt_version: str = UNKNOWN_PROMPT_VERSION
    model_version: str | None = None
    reason_code: str | None = None
    latency_ms: int = 0
    redacted_summary: str | None = None
    attempted: bool = True
    trace_id: str | None = None

    def to_payload(self, *, raw_values_keys: Sequence[str] = ()) -> dict[str, object]:
        model_version = self.model_version if self.model_version is not None else self.model_name
        structured_fields = sorted(str(key) for key in raw_values_keys)
        # 中文注释：trace 同时输出 canonical 字段和旧 telemetry 字段。
        # 这样 provider 契约能收敛到 provider_name/reason_code，同时不打断现有
        # API、benchmark 和 worker 测试仍读取 provider/error_code 的兼容路径。
        # raw_text 只承载 provider 层脱敏摘要，不能写入凭证全文或流水明细。
        return {
            "provider_name": self.provider_name,
            "model_name": self.model_name,
            "prompt_ref": self.prompt_ref,
            "prompt_version": self.prompt_version or UNKNOWN_PROMPT_VERSION,
            "model_version": model_version,
            "raw_text": self.redacted_summary,
            "structured_fields": structured_fields,
            "reason_code": self.reason_code,
            "latency_ms": self.latency_ms,
            "redacted_summary": self.redacted_summary,
            "trace_id": self.trace_id,
            "provider": self.provider_name,
            "model": self.model_name,
            "error_code": self.reason_code,
            "attempted": self.attempted,
            "raw_values_keys": structured_fields,
            "raw_response_excerpt": self.redacted_summary,
        }


@dataclass(frozen=True, slots=True)
class OcrProviderConfig:
    provider: str
    api_key: str
    model: str
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS


@dataclass(frozen=True, slots=True)
class InvoiceOcrProviderResult:
    provider: str
    model: str
    raw_values: Mapping[str, object]
    metadata: Mapping[str, object]


class OcrProviderError(RuntimeError):
    provider: str
    error_code: str
    safe_message: str
    transient: bool
    status_code: int | None

    def __init__(
        self,
        *,
        provider: str,
        error_code: str,
        message: str,
        transient: bool = False,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.error_code = error_code
        self.safe_message = message
        self.transient = transient
        self.status_code = status_code

    def to_metadata(self) -> dict[str, object]:
        metadata: dict[str, object] = {
            "provider": self.provider,
            "status": "failed",
            "error_code": self.error_code,
            "message": self.safe_message,
            "transient": self.transient,
        }
        if self.status_code is not None:
            metadata["status_code"] = self.status_code
        return metadata


class OcrProviderContract(Protocol):
    def extract_invoice_fields(
        self,
        *,
        source_file_path: str | Path | None,
        mime_type: str | None,
        language_hints: Sequence[str] | str | None,
        prompt_ref: str,
        prompt_version: str | None = None,
    ) -> object: ...


def resolve_ocr_provider_config(
    environ: Mapping[str, str] | None = None,
) -> OcrProviderConfig | None:
    env = os.environ if environ is None else environ
    provider = _env_value(env, PROVIDER_ENV) or _env_value(env, LEGACY_PROVIDER_ENV)
    if provider is None:
        return None

    normalized_provider = provider.lower()
    if normalized_provider != GEMINI_PROVIDER:
        raise OcrProviderError(
            provider=normalized_provider,
            error_code="unsupported_provider",
            message=f"Unsupported OCR provider: {normalized_provider}.",
        )

    api_key = _env_value(env, "GOOGLE_API_KEY") or _env_value(env, "GEMINI_API_KEY")
    if api_key is None:
        raise OcrProviderError(
            provider=GEMINI_PROVIDER,
            error_code=PROVIDER_UNAVAILABLE,
            message="GEMINI_API_KEY is required when OCR_PROVIDER=gemini.",
        )

    return OcrProviderConfig(
        provider=GEMINI_PROVIDER,
        api_key=api_key,
        model=(
            _env_value(env, GEMINI_MODEL_ENV)
            or _env_value(env, LEGACY_GEMINI_MODEL_ENV)
            or GEMINI_DEFAULT_MODEL
        ),
        timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
    )


def extract_invoice_ocr_if_enabled(
    context: SkillContext,
    arguments: Mapping[str, object],
    *,
    environ: Mapping[str, str] | None = None,
) -> InvoiceOcrProviderResult | None:
    config = resolve_ocr_provider_config(environ)
    if config is None:
        return None

    file_path = _string_arg(arguments, "preprocessed_file_path")
    if file_path is None:
        raise OcrProviderError(
            provider=config.provider,
            error_code="missing_preprocessed_file",
            message="preprocessed_file_path is required for Gemini OCR provider.",
        )

    # provider 只消费 worker 同步 dispatch 期间传入的预处理文件路径。
    # 这里不触碰任务状态、持久化 schema 或 confirmed_values，避免外部模型越过
    # 既有 checker / verifier / 人工确认信任边界。
    from keeya_skills.ingestion.gemini_ocr_provider import extract_invoice_ocr_with_gemini

    return extract_invoice_ocr_with_gemini(
        file_path=Path(file_path),
        config=config,
        prompt_text=_string_from_mapping(context.metadata, "prompt_template"),
        preprocessing_metadata=_mapping_arg(arguments, "preprocessing_metadata"),
    )


def _env_value(environ: Mapping[str, str], key: str) -> str | None:
    value = environ.get(key)
    if value is None:
        return None
    normalized_value = value.strip()
    return normalized_value or None


def _string_arg(arguments: Mapping[str, object], key: str) -> str | None:
    value = arguments.get(key)
    if value is None:
        return None
    normalized_value = str(value).strip()
    return normalized_value or None


def _string_from_mapping(arguments: Mapping[str, object], key: str) -> str | None:
    value = arguments.get(key)
    if not isinstance(value, str):
        return None
    normalized_value = value.strip()
    return normalized_value or None


def _mapping_arg(arguments: Mapping[str, object], key: str) -> Mapping[str, object] | None:
    value = arguments.get(key)
    if isinstance(value, Mapping):
        return value
    return None
