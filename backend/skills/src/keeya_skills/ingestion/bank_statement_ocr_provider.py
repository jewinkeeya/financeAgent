from __future__ import annotations

import importlib
import json
import os
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from keeya_skills.ingestion.ocr_provider import (
    FAKE_NULL_PROVIDER,
    FAKE_SUCCESS_PROVIDER,
    GEMINI_DEFAULT_MODEL,
    GEMINI_PROVIDER,
    PROVIDER_DISABLED,
    PROVIDER_UNAVAILABLE,
    TIMEOUT_PROVIDER,
    OcrProviderConfig,
    OcrProviderError,
)
from keeya_skills.llm_debug_logging import log_llm_request, log_llm_response

BANK_STATEMENT_OCR_PROVIDER_ENV = "KEEYA_BANK_STATEMENT_OCR_PROVIDER"
BANK_STATEMENT_OCR_GEMINI_MODEL_ENV = "KEEYA_BANK_STATEMENT_OCR_GEMINI_MODEL"
BANK_STATEMENT_OCR_TIMEOUT_ENV = "KEEYA_BANK_STATEMENT_OCR_TIMEOUT_SECONDS"
LEGACY_BANK_OCR_PROVIDER_ENV = "KEEYA_BANK_OCR_PROVIDER"
LEGACY_BANK_OCR_GEMINI_MODEL_ENV = "KEEYA_BANK_OCR_GEMINI_MODEL"
LEGACY_INVOICE_OCR_PROVIDER_ENV = "OCR_PROVIDER"
LEGACY_INVOICE_OCR_GEMINI_MODEL_ENV = "OCR_GEMINI_MODEL"
INVOICE_OCR_PROVIDER_ENV = "KEEYA_INVOICE_OCR_PROVIDER"
INVOICE_OCR_GEMINI_MODEL_ENV = "KEEYA_INVOICE_OCR_GEMINI_MODEL"
DISABLED_PROVIDER = "disabled"
ERROR_PROVIDER = "error"
INVALID_JSON_PROVIDER = "invalid_json"
DEFAULT_BANK_STATEMENT_OCR_MODEL = GEMINI_DEFAULT_MODEL
DEFAULT_BANK_STATEMENT_OCR_TIMEOUT_SECONDS = 45.0
MAX_BANK_STATEMENT_OCR_TIMEOUT_SECONDS = 45.0
TRANSIENT_STATUS_CODES = {429, 502, 504}
TRANSIENT_BACKOFF_SECONDS = (2.0, 4.0, 8.0)
BANK_STATEMENT_OCR_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "text": {"type": "string"},
        "confidence": {"type": ["number", "null"]},
    },
    "required": ["text"],
}
BANK_STATEMENT_GEMINI_OCR_PROMPT = """\
Extract visible raw text from this scanned bank statement PDF.
Return JSON only with fields: text, confidence.
Preserve transaction row order, dates, amounts, signs, currencies, counterparties,
references, and balances when visible. Do not infer missing values.
This is OCR text for bank_statement_parse; never produce confirmed accounting values.
"""


@dataclass(frozen=True, slots=True)
class BankStatementOcrProviderResult:
    extracted_text: str | None
    pages_processed: int
    provider: str
    model: str
    error_code: str | None
    trace: Mapping[str, object]


class GeminiFilesClient(Protocol):
    def upload(self, *, file: str) -> object: ...


class GeminiModelsClient(Protocol):
    def generate_content(
        self,
        *,
        model: str,
        contents: Sequence[object],
        config: object,
    ) -> object: ...


class GeminiClient(Protocol):
    files: GeminiFilesClient
    models: GeminiModelsClient


def resolve_bank_statement_ocr_provider_config(
    environ: Mapping[str, str] | None = None,
) -> OcrProviderConfig | None:
    # 中文注释：银行流水扫描 PDF OCR 与凭证 OCR 使用同一类 Gemini provider，
    # 但入口环境变量独立。这样部署侧可以复用 GEMINI_API_KEY，又不会误读
    # Main Agent / Verifier Agent 的 provider、model 或 Anthropic key。
    env = os.environ if environ is None else environ
    provider = (
        _env_value(env, BANK_STATEMENT_OCR_PROVIDER_ENV)
        or _env_value(env, LEGACY_BANK_OCR_PROVIDER_ENV)
        or _env_value(env, INVOICE_OCR_PROVIDER_ENV)
        or _env_value(env, LEGACY_INVOICE_OCR_PROVIDER_ENV)
    )
    if provider is None:
        return None

    normalized_provider = provider.casefold()
    if normalized_provider in {DISABLED_PROVIDER, FAKE_SUCCESS_PROVIDER, FAKE_NULL_PROVIDER}:
        return OcrProviderConfig(
            provider=normalized_provider,
            api_key="",
            model=_resolved_model(env),
            timeout_seconds=_bank_statement_ocr_timeout_seconds(env),
        )
    if normalized_provider in {ERROR_PROVIDER, TIMEOUT_PROVIDER, INVALID_JSON_PROVIDER}:
        return OcrProviderConfig(
            provider=normalized_provider,
            api_key="",
            model=_resolved_model(env),
            timeout_seconds=_bank_statement_ocr_timeout_seconds(env),
        )
    if normalized_provider != GEMINI_PROVIDER:
        raise OcrProviderError(
            provider=normalized_provider,
            error_code="unsupported_provider",
            message=f"Unsupported bank statement OCR provider: {normalized_provider}.",
        )

    api_key = _env_value(env, "GEMINI_API_KEY") or _env_value(env, "GOOGLE_API_KEY")
    if api_key is None:
        raise OcrProviderError(
            provider=GEMINI_PROVIDER,
            error_code=PROVIDER_UNAVAILABLE,
            message="GEMINI_API_KEY is required for bank statement Gemini OCR.",
        )
    return OcrProviderConfig(
        provider=GEMINI_PROVIDER,
        api_key=api_key,
        model=_resolved_model(env),
        timeout_seconds=_bank_statement_ocr_timeout_seconds(env),
    )


def extract_bank_statement_ocr_with_gemini(
    *,
    pdf_bytes: bytes,
    source_file_id: str,
    file_name: str | None,
    config: OcrProviderConfig,
    max_pages: int = 20,
    client: GeminiClient | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> BankStatementOcrProviderResult:
    # 中文注释：Gemini 返回的内容只作为“银行流水 raw extraction text”。
    # 这里不生成 confirmed_values、不写记忆、不进入 PRD09；后续必须重新经过
    # parse_bank_statement_text 与 checker 才能形成可展示的流水解析结果。
    if not pdf_bytes:
        return _result(
            extracted_text=None,
            pages_processed=0,
            provider=config.provider,
            model=config.model,
            error_code="scanned_pdf_bytes_missing",
            trace={
                "source_file_id": source_file_id,
                "file_name": file_name,
                "max_pages": max_pages,
                "pdf_bytes": 0,
            },
        )

    gemini_client = client or _build_client(
        config.api_key,
        timeout_seconds=config.timeout_seconds,
    )
    started = time.perf_counter()
    with tempfile.NamedTemporaryFile(suffix=".pdf") as pdf_file:
        pdf_file.write(pdf_bytes)
        pdf_file.flush()
        uploaded_file = _upload_pdf(
            client=gemini_client,
            file_path=Path(pdf_file.name),
            model=config.model,
        )
        response, retry_trace = _generate_text(
            client=gemini_client,
            uploaded_file=uploaded_file,
            config=config,
            source_file_id=source_file_id,
            file_name=file_name,
            max_pages=max_pages,
            sleep=sleep,
        )

    payload = _response_payload(response)
    text = _payload_text(payload)
    confidence = _payload_confidence(payload)
    trace: dict[str, object] = {
        "provider": config.provider,
        "model": config.model,
        "source_file_id": source_file_id,
        "file_name": file_name,
        "max_pages": max_pages,
        "pdf_bytes": len(pdf_bytes),
        "latency_ms": _latency_ms(started),
        **retry_trace,
    }
    if confidence is not None:
        trace["confidence"] = confidence
    return _result(
        extracted_text=text,
        pages_processed=1 if text else 0,
        provider=config.provider,
        model=config.model,
        error_code=None if text else "empty_extracted_text",
        trace=trace,
    )


def fake_bank_statement_ocr_result(
    *,
    config: OcrProviderConfig | None,
    pdf_bytes: bytes,
    source_file_id: str,
    file_name: str | None,
) -> BankStatementOcrProviderResult:
    # 中文注释：fake/disabled provider 只用于本地回归和配置失效收口。
    # 即使 fake_success 返回文本，也会走和真实 OCR 一致的 parser/checker 路径。
    provider = config.provider if config is not None else DISABLED_PROVIDER
    model = config.model if config is not None else _resolved_model(os.environ)
    trace = {
        "provider": provider,
        "model": model,
        "source_file_id": source_file_id,
        "file_name": file_name,
        "pdf_bytes": len(pdf_bytes),
    }
    if provider == FAKE_SUCCESS_PROVIDER:
        return _result(
            extracted_text="\n".join(
                [
                    "2024-03-15 CARD SHOP -12.34 EUR",
                    "2024-03-16 CLIENT PAYMENT 200.00 EUR",
                ]
            ),
            pages_processed=1,
            provider=provider,
            model=model,
            error_code=None,
            trace={**trace, "fixture": "fake_success"},
        )
    if provider == FAKE_NULL_PROVIDER:
        return _result(
            extracted_text=None,
            pages_processed=0,
            provider=provider,
            model=model,
            error_code="empty_extracted_text",
            trace={**trace, "fixture": "fake_null"},
        )
    if provider == DISABLED_PROVIDER:
        return _result(
            extracted_text=None,
            pages_processed=0,
            provider=provider,
            model=model,
            error_code=PROVIDER_DISABLED,
            trace=trace,
        )
    if provider == TIMEOUT_PROVIDER:
        return _result(
            extracted_text=None,
            pages_processed=0,
            provider=provider,
            model=model,
            error_code="provider_timeout",
            trace={**trace, "fixture": "timeout"},
        )
    if provider == INVALID_JSON_PROVIDER:
        return _result(
            extracted_text=None,
            pages_processed=0,
            provider=provider,
            model=model,
            error_code="invalid_json",
            trace={**trace, "fixture": "invalid_json"},
        )
    return _result(
        extracted_text=None,
        pages_processed=0,
        provider=provider,
        model=model,
        error_code="provider_unavailable",
        trace=trace,
    )


def is_fake_or_disabled_provider(config: OcrProviderConfig | None) -> bool:
    if config is None:
        return True
    return config.provider in {
        DISABLED_PROVIDER,
        FAKE_SUCCESS_PROVIDER,
        FAKE_NULL_PROVIDER,
        ERROR_PROVIDER,
        TIMEOUT_PROVIDER,
        INVALID_JSON_PROVIDER,
    }


def _upload_pdf(*, client: GeminiClient, file_path: Path, model: str) -> object:
    call_id = log_llm_request(
        call_site="ocr.gemini_bank_statement.upload",
        provider=GEMINI_PROVIDER,
        model=None,
        request={"sdk_method": "google.genai.files.upload", "file_suffix": file_path.suffix},
    )
    try:
        uploaded_file = client.files.upload(file=str(file_path))
    except Exception as exc:
        log_llm_response(
            call_id=call_id,
            call_site="ocr.gemini_bank_statement.upload",
            provider=GEMINI_PROVIDER,
            model=None,
            response={
                "sdk_method": "google.genai.files.upload",
                "error_type": type(exc).__name__,
                "status_code": _status_code_from_exception(exc),
            },
        )
        raise _classify_generation_error(exc, model=model) from exc
    log_llm_response(
        call_id=call_id,
        call_site="ocr.gemini_bank_statement.upload",
        provider=GEMINI_PROVIDER,
        model=None,
        response=_loggable_upload(uploaded_file),
    )
    return uploaded_file


def _generate_text(
    *,
    client: GeminiClient,
    uploaded_file: object,
    config: OcrProviderConfig,
    source_file_id: str,
    file_name: str | None,
    max_pages: int,
    sleep: Callable[[float], None],
) -> tuple[object, dict[str, object]]:
    generation_config = _build_generation_config()
    transient_retry_count = 0
    invalid_response_retry_count = 0
    while True:
        call_id = log_llm_request(
            call_site="ocr.gemini_bank_statement",
            provider=GEMINI_PROVIDER,
            model=config.model,
            request={
                "sdk_method": "google.genai.models.generate_content",
                "model": config.model,
                "source_file_id": source_file_id,
                "file_name": file_name,
                "max_pages": max_pages,
                "contents": ["<uploaded_pdf>", BANK_STATEMENT_GEMINI_OCR_PROMPT],
                "retry_state": {
                    "transient_retry_count": transient_retry_count,
                    "invalid_response_retry_count": invalid_response_retry_count,
                },
            },
        )
        try:
            response = client.models.generate_content(
                model=config.model,
                contents=[
                    uploaded_file,
                    _prompt(
                        source_file_id=source_file_id,
                        file_name=file_name,
                        max_pages=max_pages,
                    ),
                ],
                config=generation_config,
            )
        except Exception as exc:
            log_llm_response(
                call_id=call_id,
                call_site="ocr.gemini_bank_statement",
                provider=GEMINI_PROVIDER,
                model=config.model,
                response={
                    "error_type": type(exc).__name__,
                    "status_code": _status_code_from_exception(exc),
                },
            )
            provider_error = _classify_generation_error(exc, model=config.model)
            if (
                provider_error.transient
                and transient_retry_count < len(TRANSIENT_BACKOFF_SECONDS)
            ):
                sleep(TRANSIENT_BACKOFF_SECONDS[transient_retry_count])
                transient_retry_count += 1
                continue
            raise provider_error from exc

        log_llm_response(
            call_id=call_id,
            call_site="ocr.gemini_bank_statement",
            provider=GEMINI_PROVIDER,
            model=config.model,
            response=_loggable_response(response),
        )
        try:
            _response_payload(response)
        except OcrProviderError:
            if invalid_response_retry_count < 1:
                invalid_response_retry_count += 1
                continue
            raise
        return response, {
            "transient_retry_count": transient_retry_count,
            "invalid_response_retry_count": invalid_response_retry_count,
        }


def _prompt(*, source_file_id: str, file_name: str | None, max_pages: int) -> str:
    return "\n".join(
        [
            f"source_file_id={source_file_id}",
            f"file_name={file_name or 'unknown'}",
            f"max_pages={max_pages}",
            BANK_STATEMENT_GEMINI_OCR_PROMPT,
        ]
    )


def _response_payload(response: object) -> Mapping[str, object]:
    # 中文注释：只接受 Gemini SDK 的 parsed JSON 或可解析 JSON 文本。
    # 非 JSON、非对象或缺少 text 的返回都要转成稳定 error_code，避免扫描件
    # 被误当成普通文件解析。
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, Mapping):
        return cast(Mapping[str, object], parsed)

    text = getattr(response, "text", None)
    if not isinstance(text, str) or not text.strip():
        raise OcrProviderError(
            provider=GEMINI_PROVIDER,
            error_code="invalid_json",
            message="Gemini bank statement OCR response did not contain JSON text.",
        )
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise OcrProviderError(
            provider=GEMINI_PROVIDER,
            error_code="invalid_json",
            message="Gemini bank statement OCR response was not valid JSON.",
        ) from exc
    if not isinstance(payload, Mapping):
        raise OcrProviderError(
            provider=GEMINI_PROVIDER,
            error_code="invalid_schema",
            message="Gemini bank statement OCR response must be an object.",
        )
    return cast(Mapping[str, object], payload)


def _payload_text(payload: Mapping[str, object]) -> str | None:
    value = payload.get("text")
    if not isinstance(value, str):
        raise OcrProviderError(
            provider=GEMINI_PROVIDER,
            error_code="invalid_schema",
            message="Gemini bank statement OCR response requires text as a string.",
        )
    stripped = value.strip()
    return stripped or None


def _payload_confidence(payload: Mapping[str, object]) -> float | None:
    value = payload.get("confidence")
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _build_client(api_key: str, *, timeout_seconds: float) -> GeminiClient:
    try:
        genai_module = importlib.import_module("google.genai")
    except ModuleNotFoundError as exc:
        raise OcrProviderError(
            provider=GEMINI_PROVIDER,
            error_code=PROVIDER_UNAVAILABLE,
            message="google-genai is required for bank statement Gemini OCR provider.",
        ) from exc
    client_class = cast(Callable[..., GeminiClient], vars(genai_module)["Client"])
    try:
        return client_class(
            api_key=api_key,
            http_options={"timeout": int(timeout_seconds * 1000)},
        )
    except TypeError:
        return client_class(api_key=api_key)


def _build_generation_config() -> object:
    try:
        types_module = importlib.import_module("google.genai.types")
    except ModuleNotFoundError:
        return {
            "response_mime_type": "application/json",
            "response_json_schema": BANK_STATEMENT_OCR_SCHEMA,
        }
    config_class = cast(Callable[..., object], vars(types_module)["GenerateContentConfig"])
    return config_class(
        response_mime_type="application/json",
        response_json_schema=BANK_STATEMENT_OCR_SCHEMA,
    )


def _classify_generation_error(exc: Exception, *, model: str) -> OcrProviderError:
    _ = model
    status_code = _status_code_from_exception(exc)
    if status_code in TRANSIENT_STATUS_CODES:
        return OcrProviderError(
            provider=GEMINI_PROVIDER,
            error_code="transient_provider_error",
            message=f"Gemini bank statement OCR request failed with HTTP {status_code}.",
            transient=True,
            status_code=status_code,
        )
    return OcrProviderError(
        provider=GEMINI_PROVIDER,
        error_code="provider_call_failed",
        message="Gemini bank statement OCR request failed.",
        status_code=status_code,
    )


def _status_code_from_exception(exc: Exception) -> int | None:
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


def _loggable_upload(uploaded_file: object) -> dict[str, object]:
    if isinstance(uploaded_file, Mapping):
        return {
            str(key): value
            for key, value in uploaded_file.items()
            if key in {"name", "display_name", "uri", "mime_type", "state", "uploaded_file"}
        }
    payload: dict[str, object] = {"uploaded_file_type": type(uploaded_file).__name__}
    for field_name in ("name", "display_name", "uri", "mime_type", "state"):
        value = getattr(uploaded_file, field_name, None)
        if value is not None:
            payload[field_name] = value
    return payload


def _loggable_response(response: object) -> dict[str, object]:
    payload: dict[str, object] = {"response_type": type(response).__name__}
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, Mapping):
        payload["json_object_keys"] = sorted(str(key) for key in parsed)
        payload["text_length"] = len(str(parsed.get("text") or ""))
        return payload
    text = getattr(response, "text", None)
    if isinstance(text, str):
        payload["text_length"] = len(text)
    return payload


def _result(
    *,
    extracted_text: str | None,
    pages_processed: int,
    provider: str,
    model: str,
    error_code: str | None,
    trace: Mapping[str, object],
) -> BankStatementOcrProviderResult:
    return BankStatementOcrProviderResult(
        extracted_text=extracted_text,
        pages_processed=pages_processed,
        provider=provider,
        model=model,
        error_code=error_code,
        trace=dict(trace),
    )


def _resolved_model(env: Mapping[str, str]) -> str:
    return (
        _env_value(env, BANK_STATEMENT_OCR_GEMINI_MODEL_ENV)
        or _env_value(env, LEGACY_BANK_OCR_GEMINI_MODEL_ENV)
        or _env_value(env, INVOICE_OCR_GEMINI_MODEL_ENV)
        or _env_value(env, LEGACY_INVOICE_OCR_GEMINI_MODEL_ENV)
        or DEFAULT_BANK_STATEMENT_OCR_MODEL
    )


def _bank_statement_ocr_timeout_seconds(env: Mapping[str, str] | None = None) -> float:
    environ = os.environ if env is None else env
    value = _env_value(environ, BANK_STATEMENT_OCR_TIMEOUT_ENV)
    if value is None:
        return DEFAULT_BANK_STATEMENT_OCR_TIMEOUT_SECONDS
    try:
        parsed = float(value)
    except ValueError:
        return DEFAULT_BANK_STATEMENT_OCR_TIMEOUT_SECONDS
    if parsed <= 0:
        return DEFAULT_BANK_STATEMENT_OCR_TIMEOUT_SECONDS
    return min(parsed, MAX_BANK_STATEMENT_OCR_TIMEOUT_SECONDS)


def _latency_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))


def _env_value(environ: Mapping[str, str], key: str) -> str | None:
    value = environ.get(key)
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None
