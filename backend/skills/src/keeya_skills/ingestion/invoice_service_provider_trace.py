from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import cast

from keeya_skills.context import SkillContext
from keeya_skills.ingestion import invoice_ocr_provider
from keeya_skills.ingestion.invoice_excel_mime import normalize_invoice_excel_mime_type
from keeya_skills.ingestion.invoice_service_values import (
    INVOICE_VALUE_KEYS,
    _mapping_arg,
    _string_arg,
)
from keeya_skills.ingestion.ocr_provider import UNKNOWN_PROMPT_VERSION, OcrProviderTrace

DETERMINISTIC_XLSX_PARSE_TRACE_TYPE = "deterministic_xlsx_parse"
# 中文注释：provider failure trace 是独立 trace_type，避免和 provider success
# trace、deterministic Excel trace 混用。它只表达外部 provider 调用失败事实，
# 不承载 OCR 候选字段，也不改变 checker 的业务 reason。
PROVIDER_FAILURE_TRACE_TYPE = "provider_failure"
PROVIDER_QUOTA_EXCEEDED = "PROVIDER_QUOTA_EXCEEDED"
PROVIDER_EMPTY_RESPONSE = "PROVIDER_EMPTY_RESPONSE"
PROVIDER_TIMEOUT = "PROVIDER_TIMEOUT"
PROVIDER_NETWORK_ERROR = "PROVIDER_NETWORK_ERROR"
_PROVIDER_FAILURE_REASON_CODES = frozenset(
    {
        PROVIDER_QUOTA_EXCEEDED,
        PROVIDER_EMPTY_RESPONSE,
        PROVIDER_TIMEOUT,
        PROVIDER_NETWORK_ERROR,
    }
)


def _provider_injectable_raw_values(values: Mapping[str, object]) -> dict[str, object]:
    injectable_keys = set(INVOICE_VALUE_KEYS) | {"document_type"}
    raw_values: dict[str, object] = {}
    for key, value in values.items():
        if key not in injectable_keys:
            continue
        if value in (None, "", [], {}):
            continue
        raw_values[str(key)] = value
    return raw_values


def _provider_trace(
    provider_result: invoice_ocr_provider.InvoiceOcrResult,
    provider_raw_values: Mapping[str, object],
) -> dict[str, object]:
    if _is_provider_failure_result(provider_result):
        return build_provider_failure_trace(
            reason_code=str(provider_result.error_code),
            http_status=_optional_int(getattr(provider_result, "http_status", None)),
            retry_count=_non_negative_int(getattr(provider_result, "retry_count", 0)),
            last_attempt_at_iso=_optional_string(
                getattr(provider_result, "last_attempt_at_iso", None),
            ),
            provider_name=provider_result.provider,
        )

    trace = getattr(provider_result, "trace", None)
    if isinstance(trace, OcrProviderTrace):
        return trace.to_payload(raw_values_keys=sorted(provider_raw_values))

    # 中文注释：部分单元测试和历史调用方仍用 SimpleNamespace 或旧版
    # InvoiceOcrResult 伪造 provider 返回值。这里补齐 canonical+legacy trace 字段，
    # 保证迁移 provider 契约时不破坏旧测试替身，也不丢 telemetry 兼容字段。
    fallback_trace = OcrProviderTrace(
        provider_name=provider_result.provider,
        model_name=provider_result.model,
        prompt_ref=provider_result.prompt_ref,
        prompt_version=UNKNOWN_PROMPT_VERSION,
        model_version=provider_result.model,
        reason_code=provider_result.error_code,
        latency_ms=provider_result.latency_ms,
        redacted_summary=_safe_provider_excerpt(provider_result.raw_response_excerpt),
        attempted=provider_result.error_code != "provider_disabled",
        trace_id=getattr(provider_result, "trace_id", None),
    )
    return fallback_trace.to_payload(raw_values_keys=sorted(provider_raw_values))


def build_provider_failure_trace(
    reason_code: str,
    http_status: int | None,
    retry_count: int,
    last_attempt_at_iso: str | None,
    provider_name: str,
) -> dict[str, object]:
    """构造 provider 失败的结构化 trace payload。"""

    # 中文注释：failure trace 与 provider success trace 分开构造，避免把
    # “provider 已失败”的事实伪装成 raw_values 成功抽取。这里仅保留
    # provider 诊断字段，不写 OCR 候选值，也不改变 checker 的业务 reason。
    canonical_reason_code = _canonical_provider_failure_reason_code(reason_code)
    return {
        "trace_type": PROVIDER_FAILURE_TRACE_TYPE,
        "reason_code": canonical_reason_code,
        "error_code": canonical_reason_code,
        "http_status": http_status,
        "retry_count": _non_negative_int(retry_count),
        "last_attempt_at": last_attempt_at_iso,
        "provider_name": provider_name,
        "provider": provider_name,
        "attempted": True,
    }


def _is_provider_failure_result(provider_result: invoice_ocr_provider.InvoiceOcrResult) -> bool:
    error_code = getattr(provider_result, "error_code", None)
    if not isinstance(error_code, str) or not error_code.strip():
        return False
    return _canonical_provider_failure_reason_code(error_code) in _PROVIDER_FAILURE_REASON_CODES


def _canonical_provider_failure_reason_code(reason_code: str) -> str:
    normalized_reason_code = reason_code.strip().casefold()
    if reason_code in _PROVIDER_FAILURE_REASON_CODES:
        return reason_code
    if normalized_reason_code in {"provider_quota", "quota_exhausted", "quota"}:
        return PROVIDER_QUOTA_EXCEEDED
    if normalized_reason_code in {"provider_empty", "provider_empty_response", "empty_response"}:
        return PROVIDER_EMPTY_RESPONSE
    if normalized_reason_code in {"provider_timeout", "timeout"}:
        return PROVIDER_TIMEOUT
    if normalized_reason_code in {
        "provider_unavailable",
        "provider_call_failed",
        "provider_network_error",
        "transient_provider_error",
        "network_error",
    }:
        return PROVIDER_NETWORK_ERROR
    return reason_code


def _non_negative_int(value: object) -> int:
    parsed = _coerce_int(value)
    if parsed is None:
        return 0
    return max(0, parsed)


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    return _coerce_int(value)


def _coerce_int(value: object) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _optional_string(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized_value = value.strip()
    return normalized_value or None


def _safe_provider_excerpt(raw_response_excerpt: object | None) -> str | None:
    if raw_response_excerpt is None:
        return None
    text = str(raw_response_excerpt)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return f"text_excerpt_length={len(text)}"
    if isinstance(payload, Mapping):
        return json.dumps(
            {"json_object_keys": sorted(str(key) for key in payload)},
            ensure_ascii=False,
        )
    return f"json_{type(payload).__name__}"


def _skipped_provider_trace(
    arguments: Mapping[str, object],
    context: SkillContext,
) -> dict[str, object]:
    return OcrProviderTrace(
        provider_name="not_attempted",
        model_name=None,
        prompt_ref=_provider_prompt_ref(arguments, context),
        prompt_version=_provider_prompt_version(arguments, context),
        model_version=None,
        reason_code=None,
        latency_ms=0,
        redacted_summary=None,
        attempted=False,
    ).to_payload(raw_values_keys=[])


def _deterministic_xlsx_parse_trace(
    *,
    candidate_sheet_names: Sequence[str] = (),
    excel_format: str,
    matched_field_count: int,
    parser_version: str,
    reason_code: str | None,
    selected_sheet_name: str | None,
) -> dict[str, object]:
    """构造结构化 Excel 解析路径的 provider trace 兼容 payload。"""

    # 中文注释：Excel 凭证解析是确定性结构化输入路径，语义上仍复用
    # `ocr_provider_trace` 作为“有没有调用视觉 provider”的审计口径，但
    # provider/model/prompt 字段必须稳定显示未调用，避免误读成 Gemini/Anthropic
    # 尝试失败后才回退到本地 parser。
    trace = OcrProviderTrace(
        provider_name="deterministic_xlsx_parse",
        model_name=None,
        prompt_ref=cast(str, None),
        prompt_version=UNKNOWN_PROMPT_VERSION,
        model_version=None,
        reason_code=reason_code,
        latency_ms=0,
        redacted_summary=None,
        attempted=False,
    ).to_payload(raw_values_keys=[])
    trace.update(
        {
            "trace_type": DETERMINISTIC_XLSX_PARSE_TRACE_TYPE,
            "selected_sheet_name": selected_sheet_name,
            "matched_field_count": matched_field_count,
            "parser_version": parser_version,
            "excel_format": excel_format,
            "candidate_sheet_names": list(candidate_sheet_names),
        }
    )
    return trace


def _provider_source_file_path(
    arguments: Mapping[str, object],
    context: SkillContext,
) -> str | None:
    for key in ("source_file_path", "preprocessed_file_path", "temporary_file_path"):
        value = _string_arg(arguments, key)
        if value is not None:
            return value
    for metadata_key in ("ocr_preprocessing", "preprocessing_metadata"):
        metadata = _mapping_arg(context.metadata, metadata_key)
        if metadata is None:
            continue
        for path_key in ("temporary_file_path", "source_path"):
            value = _string_from_mapping(metadata, path_key)
            if value is not None:
                return value
    return None


def _provider_mime_type(
    arguments: Mapping[str, object],
    context: SkillContext,
) -> str | None:
    source_file_path = _provider_source_file_path(arguments, context)
    for key in ("mime_type", "source_mime_type"):
        value = _string_arg(arguments, key)
        if value is not None:
            return normalize_invoice_excel_mime_type(value, source_file_path=source_file_path)
    for metadata_key in ("preprocessing_metadata", "ocr_preprocessing"):
        metadata = _mapping_arg(arguments, metadata_key) or _mapping_arg(
            context.metadata,
            metadata_key,
        )
        if metadata is None:
            continue
        value = _string_from_mapping(metadata, "source_mime_type")
        if value is not None:
            return normalize_invoice_excel_mime_type(value, source_file_path=source_file_path)
        value = _mime_type_from_format(
            _string_from_mapping(metadata, "output_format")
            or _string_from_mapping(metadata, "original_format")
        )
        if value is not None:
            return normalize_invoice_excel_mime_type(value, source_file_path=source_file_path)
    return normalize_invoice_excel_mime_type(None, source_file_path=source_file_path)


def _provider_language_hints(
    arguments: Mapping[str, object],
    context: SkillContext,
) -> tuple[str, ...]:
    value = arguments.get("language_hints")
    if isinstance(value, str):
        normalized_value = value.strip()
        return (normalized_value,) if normalized_value else ()
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return tuple(str(item).strip() for item in value if str(item).strip())
    language_hint = _string_arg(arguments, "language_hint")
    if language_hint is not None:
        return (language_hint,)
    return (context.locale,) if context.locale else ()


def _provider_prompt_ref(arguments: Mapping[str, object], context: SkillContext) -> str:
    return (
        _string_arg(arguments, "prompt_ref")
        or _string_from_mapping(context.metadata, "prompt_path")
        or invoice_ocr_provider.PROMPT_REF
    )


def _provider_prompt_version(arguments: Mapping[str, object], context: SkillContext) -> str:
    return (
        _string_arg(arguments, "prompt_version")
        or _string_from_mapping(context.metadata, "prompt_version")
        or UNKNOWN_PROMPT_VERSION
    )


def _string_from_mapping(arguments: Mapping[str, object], key: str) -> str | None:
    value = arguments.get(key)
    if not isinstance(value, str):
        return None
    normalized_value = value.strip()
    return normalized_value or None


def _mime_type_from_format(format_hint: str | None) -> str | None:
    if format_hint is None:
        return None
    normalized_format = format_hint.casefold()
    if normalized_format == "pdf":
        return "application/pdf"
    if normalized_format in {"jpeg", "jpg"}:
        return "image/jpeg"
    if normalized_format == "png":
        return "image/png"
    return None
