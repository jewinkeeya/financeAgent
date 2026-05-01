from __future__ import annotations

import base64
import importlib
import json
import os
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from json import JSONDecodeError
from pathlib import Path
from typing import Any, cast

from keeya_skills.ingestion.invoice_ocr_provider_config import (
    ProviderCallError as _ProviderCallError,
)
from keeya_skills.ingestion.invoice_ocr_provider_config import (
    ProviderConfig as _ProviderConfig,
)
from keeya_skills.ingestion.invoice_ocr_provider_config import (
    mime_type_from_path as _mime_type_from_path,
)
from keeya_skills.ingestion.invoice_ocr_provider_config import (
    model_for_provider as _model_for_provider,
)
from keeya_skills.ingestion.invoice_ocr_provider_config import (
    provider_config as _provider_config,
)
from keeya_skills.ingestion.invoice_ocr_provider_config import (
    provider_name as _provider_name,
)
from keeya_skills.ingestion.invoice_ocr_provider_config import (
    resolve_source_path as _resolve_source_path,
)
from keeya_skills.ingestion.invoice_response_normalizer import (
    INVOICE_FIELD_SCHEMA,
    InvoiceResponseNormalizationError,
    empty_invoice_raw_values,
    invoice_values_from_response,
    redacted_response_summary,
    safe_error_summary,
    truncate_summary,
)
from keeya_skills.ingestion.ocr_provider import (
    ANTHROPIC_PROVIDER,
    DISABLED_PROVIDER,
    ERROR_PROVIDER,
    FAKE_NULL_PROVIDER,
    FAKE_SUCCESS_PROVIDER,
    GEMINI_PROVIDER,
    INVALID_JSON_PROVIDER,
    PROVIDER_DISABLED,
    PROVIDER_INVALID_JSON,
    TIMEOUT_PROVIDER,
    UNKNOWN_PROMPT_VERSION,
    OcrProviderConfig,
    OcrProviderTrace,
)
from keeya_skills.ingestion.ocr_provider import (
    PROMPT_REF as _PROMPT_REF,
)
from keeya_skills.ingestion.ocr_provider import (
    PROVIDER_QUOTA as _LEGACY_PROVIDER_QUOTA,
)
from keeya_skills.ingestion.ocr_provider import (
    PROVIDER_TIMEOUT as _LEGACY_PROVIDER_TIMEOUT,
)
from keeya_skills.ingestion.ocr_provider import (
    PROVIDER_UNAVAILABLE as _LEGACY_PROVIDER_UNAVAILABLE,
)
from keeya_skills.ingestion.provider_error_mapping import (
    ProviderFailureMapping,
    map_exception_to_provider_failure,
)
from keeya_skills.llm_debug_logging import log_llm_request, log_llm_response

PROMPT_REF = _PROMPT_REF

# 中文注释：这四个大写码是本任务允许的新 provider failure 输出全集。
# 旧 lowercase provider_* 只在本文件内部作为历史异常/测试替身输入做归一化，
# 不能再写入新的 trace、service payload 或 telemetry primary reason。
PROVIDER_QUOTA_EXCEEDED = "PROVIDER_QUOTA_EXCEEDED"
PROVIDER_EMPTY_RESPONSE = "PROVIDER_EMPTY_RESPONSE"
PROVIDER_TIMEOUT = "PROVIDER_TIMEOUT"
PROVIDER_NETWORK_ERROR = "PROVIDER_NETWORK_ERROR"
PROVIDER_QUOTA = PROVIDER_QUOTA_EXCEEDED
PROVIDER_UNAVAILABLE = _LEGACY_PROVIDER_UNAVAILABLE
PROVIDER_FAILURE_REASON_CODES = frozenset(
    {
        PROVIDER_QUOTA_EXCEEDED,
        PROVIDER_EMPTY_RESPONSE,
        PROVIDER_TIMEOUT,
        PROVIDER_NETWORK_ERROR,
    }
)
_LEGACY_TIMEOUT_REASON_CODES = frozenset({_LEGACY_PROVIDER_TIMEOUT, "timeout"})
_LEGACY_QUOTA_REASON_CODES = frozenset(
    {_LEGACY_PROVIDER_QUOTA, "quota_exhausted", "quota", "rate_limit"}
)
_LEGACY_NETWORK_REASON_CODES = frozenset(
    {
        _LEGACY_PROVIDER_UNAVAILABLE,
        "provider_call_failed",
        "transient_provider_error",
        "provider_network_error",
        "network_error",
    }
)


@dataclass(frozen=True, slots=True)
class InvoiceOcrResult:
    raw_values: dict[str, object]
    provider: str
    model: str | None
    prompt_ref: str
    latency_ms: int
    error_code: str | None
    raw_response_excerpt: str | None
    trace: OcrProviderTrace | None = None
    trace_id: str | None = None
    http_status: int | None = None
    retry_count: int = 0
    last_attempt_at_iso: str | None = None


def extract_invoice_fields(
    *,
    source_file_path: str | Path | None,
    mime_type: str | None,
    language_hints: Sequence[str] | str | None,
    prompt_ref: str,
    prompt_version: str | None = None,
    document_intent: str = "invoice",
) -> InvoiceOcrResult:
    started_at = time.perf_counter()
    provider = _provider_name(os.environ)
    resolved_prompt_version = prompt_version or UNKNOWN_PROMPT_VERSION
    if provider == DISABLED_PROVIDER:
        return _disabled_result(
            started_at,
            prompt_ref=prompt_ref,
            prompt_version=resolved_prompt_version,
        )
    if provider == FAKE_SUCCESS_PROVIDER:
        fake_response = (
            _fake_success_response_collection()
            if document_intent == "collection"
            else _fake_success_response()
        )
        return _success_result(
            started_at,
            provider=FAKE_SUCCESS_PROVIDER,
            model="fake-invoice-vision",
            prompt_ref=prompt_ref,
            prompt_version=resolved_prompt_version,
            response=fake_response,
            document_intent=document_intent,
        )
    if provider == FAKE_NULL_PROVIDER:
        return _error_result(
            started_at,
            provider=FAKE_NULL_PROVIDER,
            model="fake-invoice-vision",
            prompt_ref=prompt_ref,
            prompt_version=resolved_prompt_version,
            error_code=PROVIDER_EMPTY_RESPONSE,
            raw_response_excerpt=(
                '{"json_object_keys": ["amount_ttc", "invoice_date", "supplier_name"]}'
            ),
        )
    if provider == ERROR_PROVIDER:
        return _error_result(
            started_at,
            provider=ERROR_PROVIDER,
            model=None,
            prompt_ref=prompt_ref,
            prompt_version=resolved_prompt_version,
            error_code=PROVIDER_NETWORK_ERROR,
            raw_response_excerpt="simulated_provider_unavailable",
        )
    if provider == TIMEOUT_PROVIDER:
        return _error_result(
            started_at,
            provider=TIMEOUT_PROVIDER,
            model=None,
            prompt_ref=prompt_ref,
            prompt_version=resolved_prompt_version,
            error_code=PROVIDER_TIMEOUT,
            raw_response_excerpt="simulated_provider_timeout",
        )
    if provider == INVALID_JSON_PROVIDER:
        return _success_result(
            started_at,
            provider=INVALID_JSON_PROVIDER,
            model=None,
            prompt_ref=prompt_ref,
            prompt_version=resolved_prompt_version,
            response="{not-json",
        )

    try:
        config = _provider_config(provider, os.environ)
        source_path = _resolve_source_path(source_file_path)
        if source_path is None:
            raise _ProviderCallError(
                PROVIDER_INVALID_JSON,
                "source_file_path is required and must point to an existing file.",
                raw_response_excerpt="missing_source_file_path",
            )
        response = _call_provider(
            source_file_path=source_path,
            mime_type=mime_type,
            language_hints=language_hints,
            prompt_ref=prompt_ref,
            config=config,
            document_intent=document_intent,
        )
        return _success_result(
            started_at,
            provider=config.provider,
            model=config.model,
            prompt_ref=prompt_ref,
            prompt_version=resolved_prompt_version,
            response=response,
            document_intent=document_intent,
        )
    except _ProviderCallError as exc:
        reason_code = _canonical_provider_failure_reason_code(
            exc.error_code,
            http_status=exc.http_status,
            summary=exc.raw_response_excerpt or str(exc),
        )
        return _error_result(
            started_at,
            provider=provider,
            model=_model_for_provider(provider),
            prompt_ref=prompt_ref,
            prompt_version=resolved_prompt_version,
            error_code=reason_code,
            raw_response_excerpt=exc.raw_response_excerpt or str(exc),
            http_status=exc.http_status,
            retry_count=exc.retry_count,
            last_attempt_at_iso=exc.last_attempt_at_iso,
        )
    except Exception as exc:
        failure = _invoice_provider_failure_from_exception(exc)
        return _error_result(
            started_at,
            provider=provider,
            model=_model_for_provider(provider),
            prompt_ref=prompt_ref,
            prompt_version=resolved_prompt_version,
            error_code=failure.reason_code,
            raw_response_excerpt=failure.redacted_summary,
            http_status=_http_status_from_exception(exc),
        )


def _fake_success_response() -> dict[str, object]:
    # 中文注释：fake_success 是本地 smoke 的外部 provider 替身。
    # 它必须提供足够的法定要素让 checker PASS，但仍只返回 raw OCR 候选；
    # confirmed_fields 只能由 worker runtime 的 PASS promotion 生成。
    return {
        "supplier_name": "阿里云计算有限公司",
        "supplier_siren": "55210055400013",
        "supplier_tva_no": "FR12552100554",
        "invoice_number": "FAKE-INV-2026-0001",
        "invoice_date": "2026-03-18",
        "amount_ht": "100.00",
        "tva_rate": "20",
        "tva_amount": "20.00",
        "amount_ttc": "120.00",
        "currency": "EUR",
        "document_type": "Facture",
    }


def _fake_success_response_collection() -> dict[str, object]:
    # 中文注释：collection 模式的 fake_success 替身，用于回款审批本地 smoke。
    # 核心字段为 payment_date / received_amount / sender_name，不含发票要素。
    return {
        "document_type": "bank_receipt",
        "sender_name": "ACME Corp",
        "bank_reference": "FAKE-TXN-2026-0001",
        "payment_date": "2026-04-10",
        "received_amount": "5000.00",
        "currency": "EUR",
    }


def _call_provider(
    *,
    source_file_path: Path,
    mime_type: str | None,
    language_hints: Sequence[str] | str | None,
    prompt_ref: str,
    config: _ProviderConfig,
    document_intent: str = "invoice",
) -> object:
    if config.provider == GEMINI_PROVIDER:
        return _call_gemini_provider(
            source_file_path=source_file_path,
            mime_type=mime_type,
            language_hints=language_hints,
            prompt_ref=prompt_ref,
            config=config,
            document_intent=document_intent,
        )
    return _call_anthropic_provider(
        source_file_path=source_file_path,
        mime_type=mime_type,
        language_hints=language_hints,
        prompt_ref=prompt_ref,
        config=config,
        document_intent=document_intent,
    )


def _call_gemini_provider(
    *,
    source_file_path: Path,
    mime_type: str | None,
    language_hints: Sequence[str] | str | None,
    prompt_ref: str,
    config: _ProviderConfig,
    document_intent: str = "invoice",
) -> object:
    from keeya_skills.ingestion.gemini_ocr_provider import extract_invoice_ocr_with_gemini

    provider_config = OcrProviderConfig(
        provider=GEMINI_PROVIDER,
        api_key=config.api_key,
        model=config.model,
        timeout_seconds=config.timeout_seconds,
    )
    result = extract_invoice_ocr_with_gemini(
        file_path=source_file_path,
        config=provider_config,
        prompt_text=_provider_prompt(
            mime_type=mime_type,
            language_hints=language_hints,
            prompt_ref=prompt_ref,
            document_intent=document_intent,
        ),
    )
    return dict(result.raw_values)


def _call_anthropic_provider(
    *,
    source_file_path: Path,
    mime_type: str | None,
    language_hints: Sequence[str] | str | None,
    prompt_ref: str,
    config: _ProviderConfig,
    document_intent: str = "invoice",
) -> object:
    try:
        httpx_module = importlib.import_module("httpx")
    except ModuleNotFoundError as exc:
        raise _ProviderCallError(
            PROVIDER_UNAVAILABLE,
            "httpx is required for Anthropic invoice OCR.",
            raw_response_excerpt="missing_httpx",
        ) from exc
    timeout_class = cast(Any, vars(httpx_module)["Timeout"])
    client_class = cast(Any, vars(httpx_module)["Client"])
    timeout_error = cast(type[BaseException], vars(httpx_module)["TimeoutException"])
    request_payload = _anthropic_request_payload(
        source_file_path=source_file_path,
        mime_type=mime_type,
        language_hints=language_hints,
        prompt_ref=prompt_ref,
        model=config.model,
        document_intent=document_intent,
    )
    headers = {
        "x-api-key": config.api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    debug_call_id = log_llm_request(
        call_site="ocr.invoice_provider.anthropic",
        provider=ANTHROPIC_PROVIDER,
        model=config.model,
        request={
            "method": "POST",
            "url": "https://api.anthropic.com/v1/messages",
            "headers": _loggable_anthropic_headers(headers),
            "json": _loggable_anthropic_request_payload(request_payload),
        },
    )
    started = time.perf_counter()
    try:
        with client_class(timeout=timeout_class(config.timeout_seconds)) as client:
            response = client.post(
                "https://api.anthropic.com/v1/messages",
                headers=headers,
                json=request_payload,
            )
    except timeout_error as exc:
        log_llm_response(
            call_id=debug_call_id,
            call_site="ocr.invoice_provider.anthropic",
            provider=ANTHROPIC_PROVIDER,
            model=config.model,
            response={
                "error_type": type(exc).__name__,
                "error_code": PROVIDER_TIMEOUT,
                "latency_ms": max(0, int((time.perf_counter() - started) * 1000)),
            },
        )
        raise _ProviderCallError(
            PROVIDER_TIMEOUT,
            "Anthropic invoice OCR timed out.",
            raw_response_excerpt=type(exc).__name__,
            retry_count=0,
            last_attempt_at_iso=_utc_now_iso(),
        ) from exc
    except Exception as exc:
        latency_ms = max(0, int((time.perf_counter() - started) * 1000))
        http_status = _http_status_from_exception(exc)
        reason_code = _canonical_provider_failure_reason_code(
            PROVIDER_NETWORK_ERROR,
            http_status=http_status,
            summary=f"{type(exc).__name__} {exc}",
        )
        log_llm_response(
            call_id=debug_call_id,
            call_site="ocr.invoice_provider.anthropic",
            provider=ANTHROPIC_PROVIDER,
            model=config.model,
            response={
                "error_type": type(exc).__name__,
                "error_code": reason_code,
                "status_code": http_status,
                "latency_ms": latency_ms,
            },
        )
        raise _ProviderCallError(
            reason_code,
            "Anthropic invoice OCR network call failed.",
            raw_response_excerpt=type(exc).__name__,
            http_status=http_status,
            retry_count=0,
            last_attempt_at_iso=_utc_now_iso(),
        ) from exc
    latency_ms = max(0, int((time.perf_counter() - started) * 1000))
    if _is_quota_http_response(response.status_code, response.text):
        # 中文注释：Anthropic OCR 的限流/配额错误此前只会抛业务错误码，
        # 但排查现场时看不到 provider 原始状态码和返回摘要，无法确认是配额耗尽、
        # 网关节流还是代理层误报。这里统一写入 llm.response，保持和 Gemini 调试链路一致。
        log_llm_response(
            call_id=debug_call_id,
            call_site="ocr.invoice_provider.anthropic",
            provider=ANTHROPIC_PROVIDER,
            model=config.model,
            response={
                "status_code": response.status_code,
                "text": response.text,
                "latency_ms": latency_ms,
            },
        )
        raise _ProviderCallError(
            PROVIDER_QUOTA_EXCEEDED,
            "Anthropic invoice OCR quota or rate limit was reached.",
            raw_response_excerpt=truncate_summary(response.text),
            http_status=response.status_code,
            retry_count=0,
            last_attempt_at_iso=_utc_now_iso(),
        )
    if response.status_code >= 400:
        # 中文注释：4xx/5xx 错误同样需要落统一调试日志。
        # 这样 Benchmark/本地排查都能直接看到“请求已发出，但 provider 以 HTTP 错误返回”，
        # 而不是只剩一个 provider_invalid_json 之类的聚合错误码。
        log_llm_response(
            call_id=debug_call_id,
            call_site="ocr.invoice_provider.anthropic",
            provider=ANTHROPIC_PROVIDER,
            model=config.model,
            response={
                "status_code": response.status_code,
                "text": response.text,
                "latency_ms": latency_ms,
            },
        )
        raise _ProviderCallError(
            PROVIDER_NETWORK_ERROR,
            "Anthropic invoice OCR returned an error response.",
            raw_response_excerpt=truncate_summary(response.text),
            http_status=response.status_code,
            retry_count=0,
            last_attempt_at_iso=_utc_now_iso(),
        )
    try:
        payload = response.json()
    except JSONDecodeError as exc:
        # 中文注释：provider 偶尔会返回 200 + 非 JSON 正文（常见于代理错误页）。
        # 若不记录正文摘要，现场只能看到“非 JSON”这一层结论，无法判断到底是模型平台、
        # API gateway 还是公司代理返回了 HTML/纯文本。
        log_llm_response(
            call_id=debug_call_id,
            call_site="ocr.invoice_provider.anthropic",
            provider=ANTHROPIC_PROVIDER,
            model=config.model,
            response={
                "status_code": response.status_code,
                "text": response.text,
                "latency_ms": latency_ms,
            },
        )
        raise _ProviderCallError(
            PROVIDER_INVALID_JSON,
            "Anthropic invoice OCR returned non-JSON HTTP response.",
            raw_response_excerpt=truncate_summary(response.text),
        ) from exc
    log_llm_response(
        call_id=debug_call_id,
        call_site="ocr.invoice_provider.anthropic",
        provider=ANTHROPIC_PROVIDER,
        model=config.model,
        response=_loggable_anthropic_response_payload(
            status_code=response.status_code,
            payload=payload,
        ),
    )
    return _extract_anthropic_text(payload)


def _anthropic_request_payload(
    *,
    source_file_path: Path,
    mime_type: str | None,
    language_hints: Sequence[str] | str | None,
    prompt_ref: str,
    model: str,
    document_intent: str = "invoice",
) -> dict[str, object]:
    media_type = mime_type or _mime_type_from_path(source_file_path)
    content_type = "document" if media_type == "application/pdf" else "image"
    return {
        "model": model,
        "max_tokens": 1024,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": content_type,
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": base64.b64encode(source_file_path.read_bytes()).decode("ascii"),
                        },
                    },
                    {
                        "type": "text",
                        "text": _provider_prompt(
                            mime_type=media_type,
                            language_hints=language_hints,
                            prompt_ref=prompt_ref,
                            document_intent=document_intent,
                        ),
                    },
                ],
            }
        ],
    }


def _loggable_anthropic_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {
        key: ("***redacted***" if key.casefold() == "x-api-key" else value)
        for key, value in headers.items()
    }


def _loggable_anthropic_request_payload(payload: Mapping[str, object]) -> dict[str, object]:
    messages = payload.get("messages")
    content_types: list[str] = []
    media_types: list[str] = []
    text_lengths: list[int] = []
    if isinstance(messages, Sequence) and not isinstance(messages, (str, bytes)):
        for message in messages:
            if not isinstance(message, Mapping):
                continue
            content = message.get("content")
            if not isinstance(content, Sequence) or isinstance(content, (str, bytes)):
                continue
            for item in content:
                if not isinstance(item, Mapping):
                    continue
                content_type = item.get("type")
                if isinstance(content_type, str):
                    content_types.append(content_type)
                source = item.get("source")
                if isinstance(source, Mapping) and isinstance(source.get("media_type"), str):
                    media_types.append(str(source["media_type"]))
                text = item.get("text")
                if isinstance(text, str):
                    text_lengths.append(len(text))
    # 中文注释：Anthropic request 中包含 base64 附件正文和 prompt 文本。
    # debug 日志只保留媒体类型、块类型和文本长度，避免把原始凭证或 API key
    # 写入本地 LLM debug 日志。
    return {
        "model": payload.get("model"),
        "max_tokens": payload.get("max_tokens"),
        "content_types": content_types,
        "media_types": media_types,
        "text_lengths": text_lengths,
    }


def _loggable_anthropic_response_payload(
    *,
    status_code: int,
    payload: object,
) -> dict[str, object]:
    # 中文注释：Anthropic response text 可能就是模型抽出的发票字段。
    # 这里只记录顶层字段摘要，不记录 content[].text 的完整值。
    return {
        "status_code": status_code,
        "redacted_summary": redacted_response_summary(payload),
    }


def _extract_anthropic_text(payload: object) -> str:
    if not isinstance(payload, Mapping):
        raise _ProviderCallError(
            PROVIDER_INVALID_JSON,
            "Anthropic invoice OCR response must be an object.",
            raw_response_excerpt=truncate_summary(json.dumps(payload, ensure_ascii=False)),
        )
    content = payload.get("content")
    if not isinstance(content, Sequence) or isinstance(content, (str, bytes)):
        raise _ProviderCallError(
            PROVIDER_INVALID_JSON,
            "Anthropic invoice OCR response has no content list.",
            raw_response_excerpt=truncate_summary(json.dumps(payload, ensure_ascii=False)),
        )
    text_chunks = [
        cast(str, item["text"])
        for item in content
        if isinstance(item, Mapping) and isinstance(item.get("text"), str)
    ]
    text = "\n".join(text_chunks).strip()
    if not text:
        raise _ProviderCallError(
            PROVIDER_INVALID_JSON,
            "Anthropic invoice OCR response has no text content.",
            raw_response_excerpt=truncate_summary(json.dumps(payload, ensure_ascii=False)),
        )
    return text


def _success_result(
    started_at: float,
    *,
    provider: str,
    model: str | None,
    prompt_ref: str,
    prompt_version: str,
    response: object,
    document_intent: str = "invoice",
) -> InvoiceOcrResult:
    raw_response_excerpt = redacted_response_summary(response)
    if _is_empty_provider_response(response):
        return _error_result(
            started_at,
            provider=provider,
            model=model,
            prompt_ref=prompt_ref,
            prompt_version=prompt_version,
            error_code=PROVIDER_EMPTY_RESPONSE,
            raw_response_excerpt=raw_response_excerpt or "provider_empty_response",
        )
    if document_intent == "collection":
        # 回款凭证模式：直接存储原始字段，不通过 invoice schema 校验。
        # 字段名语义不同（payment_date / received_amount 等），checker 按票据类型选核心字段。
        raw_values = dict(response) if isinstance(response, Mapping) else {}
        if not raw_values:
            return _error_result(
                started_at,
                provider=provider,
                model=model,
                prompt_ref=prompt_ref,
                prompt_version=prompt_version,
                error_code=PROVIDER_EMPTY_RESPONSE,
                raw_response_excerpt=raw_response_excerpt or "empty_collection_response",
            )
        return _result(
            raw_values=raw_values,
            provider=provider,
            model=model,
            prompt_ref=prompt_ref,
            prompt_version=prompt_version,
            started_at=started_at,
            error_code=None,
            raw_response_excerpt=raw_response_excerpt,
            attempted=True,
        )
    try:
        raw_values = invoice_values_from_response(response, require_required_keys=True)
    except InvoiceResponseNormalizationError as exc:
        return _error_result(
            started_at,
            provider=provider,
            model=model,
            prompt_ref=prompt_ref,
            prompt_version=prompt_version,
            error_code=PROVIDER_INVALID_JSON,
            raw_response_excerpt=exc.redacted_summary or raw_response_excerpt,
        )
    return _result(
        raw_values=raw_values,
        provider=provider,
        model=model,
        prompt_ref=prompt_ref,
        prompt_version=prompt_version,
        started_at=started_at,
        error_code=None,
        raw_response_excerpt=raw_response_excerpt,
        attempted=True,
    )


def _disabled_result(
    started_at: float,
    *,
    prompt_ref: str,
    prompt_version: str,
) -> InvoiceOcrResult:
    return _result(
        raw_values=empty_invoice_raw_values(),
        provider=DISABLED_PROVIDER,
        model=None,
        prompt_ref=prompt_ref,
        prompt_version=prompt_version,
        started_at=started_at,
        error_code=PROVIDER_DISABLED,
        raw_response_excerpt=None,
        attempted=False,
    )


def _error_result(
    started_at: float,
    *,
    provider: str,
    model: str | None,
    prompt_ref: str,
    prompt_version: str,
    error_code: str,
    raw_response_excerpt: str | None,
    http_status: int | None = None,
    retry_count: int = 0,
    last_attempt_at_iso: str | None = None,
) -> InvoiceOcrResult:
    return _result(
        raw_values=empty_invoice_raw_values(),
        provider=provider,
        model=model,
        prompt_ref=prompt_ref,
        prompt_version=prompt_version,
        started_at=started_at,
        error_code=error_code,
        raw_response_excerpt=safe_error_summary(raw_response_excerpt),
        attempted=error_code != PROVIDER_DISABLED,
        http_status=http_status,
        retry_count=retry_count,
        last_attempt_at_iso=last_attempt_at_iso,
    )


def _result(
    *,
    raw_values: dict[str, object],
    provider: str,
    model: str | None,
    prompt_ref: str,
    prompt_version: str,
    started_at: float,
    error_code: str | None,
    raw_response_excerpt: str | None,
    attempted: bool,
    http_status: int | None = None,
    retry_count: int = 0,
    last_attempt_at_iso: str | None = None,
) -> InvoiceOcrResult:
    latency_ms = _latency_ms(started_at)
    trace_id = uuid.uuid4().hex
    resolved_last_attempt_at_iso = last_attempt_at_iso or (_utc_now_iso() if attempted else None)
    trace = OcrProviderTrace(
        provider_name=provider,
        model_name=model,
        prompt_ref=prompt_ref,
        prompt_version=prompt_version or UNKNOWN_PROMPT_VERSION,
        model_version=model,
        reason_code=error_code,
        latency_ms=latency_ms,
        redacted_summary=raw_response_excerpt,
        attempted=attempted,
        trace_id=trace_id,
    )
    return InvoiceOcrResult(
        raw_values=raw_values,
        provider=provider,
        model=model,
        prompt_ref=prompt_ref,
        latency_ms=latency_ms,
        error_code=error_code,
        raw_response_excerpt=raw_response_excerpt,
        trace=trace,
        trace_id=trace_id,
        http_status=http_status,
        retry_count=retry_count,
        last_attempt_at_iso=resolved_last_attempt_at_iso,
    )


def _invoice_provider_failure_from_exception(exc: Exception) -> ProviderFailureMapping:
    fallback = map_exception_to_provider_failure(exc)
    http_status = _http_status_from_exception(exc)
    seed_reason_code = (
        PROVIDER_NETWORK_ERROR if isinstance(exc, ConnectionError) else fallback.reason_code
    )
    reason_code = _canonical_provider_failure_reason_code(
        seed_reason_code,
        http_status=http_status,
        summary=f"{type(exc).__name__} {exc}",
    )
    # 中文注释：本任务只在 invoice OCR provider 出口把旧 SDK/测试替身错误
    # 归一成四类结构化 provider failure；invalid JSON/schema 仍保持既有 normalizer
    # 语义，避免把 provider 格式漂移误归类成“空响应”。
    return ProviderFailureMapping(
        reason_code=reason_code,
        redacted_summary=fallback.redacted_summary or type(exc).__name__,
    )


def _canonical_provider_failure_reason_code(
    error_code: str,
    *,
    http_status: int | None = None,
    summary: str | None = None,
) -> str:
    if error_code in PROVIDER_FAILURE_REASON_CODES:
        return error_code
    normalized_error_code = error_code.strip().casefold()
    normalized_summary = (summary or "").strip().casefold()
    if _is_quota_http_response(http_status, normalized_summary):
        return PROVIDER_QUOTA_EXCEEDED
    if normalized_error_code in _LEGACY_TIMEOUT_REASON_CODES or "timeout" in normalized_error_code:
        return PROVIDER_TIMEOUT
    if normalized_error_code in _LEGACY_QUOTA_REASON_CODES or _contains_quota_signal(
        normalized_error_code,
    ):
        return PROVIDER_QUOTA_EXCEEDED
    if normalized_error_code in {"provider_empty", "provider_empty_response", "empty_response"}:
        return PROVIDER_EMPTY_RESPONSE
    if normalized_error_code in _LEGACY_NETWORK_REASON_CODES or (
        http_status is not None and http_status >= 400
    ):
        return PROVIDER_NETWORK_ERROR
    if _contains_network_signal(normalized_summary):
        return PROVIDER_NETWORK_ERROR
    if _contains_quota_signal(normalized_summary):
        return PROVIDER_QUOTA_EXCEEDED
    return error_code


def _is_empty_provider_response(response: object) -> bool:
    payload = _provider_response_payload_or_none(response)
    if payload is None:
        return response is None
    if not payload:
        return True
    source = _provider_response_mapping_source(payload)
    if not source:
        return True
    schema_properties = INVOICE_FIELD_SCHEMA.get("properties")
    if not isinstance(schema_properties, Mapping):
        return False
    invoice_field_names = {str(key) for key in schema_properties}
    if not any(str(key) in invoice_field_names for key in source):
        return False
    visible_values = [
        value
        for key, value in source.items()
        if str(key) in invoice_field_names and value not in (None, "", [], {})
    ]
    return not visible_values


def _provider_response_payload_or_none(response: object) -> Mapping[str, object] | None:
    if isinstance(response, Mapping):
        return response
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, Mapping):
        return cast(Mapping[str, object], parsed)
    text = response if isinstance(response, str) else getattr(response, "text", None)
    if not isinstance(text, str):
        return None
    normalized_text = text.strip()
    if not normalized_text:
        return {}
    try:
        payload = json.loads(normalized_text)
    except JSONDecodeError:
        return None
    if payload is None:
        return {}
    if isinstance(payload, Mapping):
        return cast(Mapping[str, object], payload)
    return None


def _provider_response_mapping_source(payload: Mapping[str, object]) -> Mapping[str, object]:
    for key in ("raw_values", "extracted_fields", "structured_output"):
        value = payload.get(key)
        if isinstance(value, Mapping):
            return cast(Mapping[str, object], value)
    return payload


def _is_quota_http_response(http_status: int | None, summary: str | None) -> bool:
    if http_status == 429:
        return True
    if http_status == 403 and _contains_quota_signal(summary or ""):
        return True
    return False


def _contains_quota_signal(value: str) -> bool:
    return any(token in value.casefold() for token in ("quota", "rate", "429", "resourceexhausted"))


def _contains_network_signal(value: str) -> bool:
    return any(token in value.casefold() for token in ("connection", "network", "reset by peer"))


def _http_status_from_exception(exc: BaseException) -> int | None:
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        return status_code
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code
    response = getattr(exc, "response", None)
    response_status_code = getattr(response, "status_code", None)
    if isinstance(response_status_code, int):
        return response_status_code
    return None


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _provider_prompt(
    *,
    mime_type: str | None,
    language_hints: Sequence[str] | str | None,
    prompt_ref: str,
    document_intent: str = "invoice",
) -> str:
    hints = ", ".join(_coerce_language_hints(language_hints)) or "unknown"
    # 中文注释：provider prompt 只要求返回 raw OCR 候选 JSON。无法识别时必须
    # null；后续 checker 是唯一业务可信收口，provider 不得输出 confirmed_values。
    base_lines = [
        f"prompt_ref={prompt_ref}",
        f"mime_type={mime_type or 'unknown'}",
        f"language_hints={hints}",
        "Return strict JSON only. No markdown, comments, or extra keys.",
        "If a field is not visible or uncertain, return null. Do not fabricate values.",
    ]
    if document_intent == "collection":
        # 回款凭证模式：提取到账语义字段，不要求发票要素。
        return "\n".join(
            [
                *base_lines,
                "Extract payment receipt / bank transfer fields from the attached document.",
                "Required keys: payment_date, received_amount. "
                "Include sender_name only when visible.",
                "Optional keys: bank_reference, currency.",
            ]
        )
    return "\n".join(
        [
            *base_lines,
            "Extract invoice/voucher fields from the attached document.",
            "Required keys: invoice_date, amount_ttc. Include supplier_name only when visible.",
            json.dumps(INVOICE_FIELD_SCHEMA, ensure_ascii=False),
        ]
    )


def _coerce_language_hints(language_hints: Sequence[str] | str | None) -> tuple[str, ...]:
    if language_hints is None:
        return ()
    if isinstance(language_hints, str):
        normalized = language_hints.strip()
        return (normalized,) if normalized else ()
    return tuple(str(item).strip() for item in language_hints if str(item).strip())


def _latency_ms(started_at: float) -> int:
    return max(0, int((time.perf_counter() - started_at) * 1000))
