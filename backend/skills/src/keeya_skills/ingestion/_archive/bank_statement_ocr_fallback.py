"""Legacy scanned-bank-PDF OCR diagnostics.

本模块保留给离线诊断和历史测试直接调用；PRD08 生产银行流水主链路不得
调用这里把扫描 PDF 转成可持久化候选，也不得据此创建 PRD09 intake。
生产路径必须在 service/router text-layer precheck 阶段以
`SCANNED_PDF_DETECTED` fail-closed。
"""

from __future__ import annotations

import importlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable, Mapping, MutableSequence, Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Protocol, TypedDict, cast, overload

from keeya_skills.ingestion.ocr_provider import (
    GEMINI_PROVIDER,
    OcrProviderConfig,
    OcrProviderError,
)

BANK_STATEMENT_SCAN_TASK_KIND = "bank_statement_scan"
DEFAULT_MAX_PAGES = 20
DEFAULT_TIMEOUT_SECONDS = 90.0
BANK_OCR_PROVIDER_ENV = "KEEYA_BANK_OCR_PROVIDER"
BANK_OCR_MODEL_ENV = "KEEYA_BANK_OCR_GEMINI_MODEL"
ANTHROPIC_PROVIDER = "anthropic"
DISABLED_PROVIDER = "disabled"
FAKE_SUCCESS_PROVIDER = "fake_success"
FAKE_NULL_PROVIDER = "fake_null"

BANK_STATEMENT_OCR_PROMPT = """\
Extract the visible text from this scanned bank statement page.
Return JSON only with fields: text, confidence.
Do not infer missing numbers, dates, balances, counterparties, or currencies.
Preserve line order so the deterministic bank statement parser can run next.
This is raw OCR text for pre-confirmation ingestion, not a trusted accounting record.
"""

BANK_STATEMENT_OCR_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "text": {"type": "string"},
        "confidence": {"type": ["number", "null"]},
    },
    "required": ["text"],
}


@dataclass(frozen=True, slots=True)
class OcrFallbackResult:
    # service-facing 结果只表达 OCR 回退执行状态和诊断信息。
    # `extracted_text` 仍是 raw extraction，不能被当作 confirmed/可信流水结果。
    extracted_text: str | None
    pages_processed: int
    provider: str
    error_code: str | None
    trace: dict[str, object]

    @property
    def provider_error_code(self) -> str | None:
        # 保留旧字段只做内部兼容读取；service-facing 契约以
        # `error_code` 为准，避免 task payload 再暴露旧 provider_error_code 命名。
        return self.error_code


class BankStatementPageOcrResult(TypedDict, total=False):
    text: str
    confidence: float | int | None
    latency_ms: int
    provider: str


class BankStatementOcrFallbackResult(TypedDict):
    text_per_page: list[str]
    ocr_provider: str
    ocr_latency_ms: int
    ocr_confidence: float | None
    warnings: list[dict[str, object]]
    pages_attempted: int
    pages_succeeded: int
    task_kind: str


class BankStatementScanProvider(Protocol):
    provider_name: str

    def extract_text_from_pdf_page(
        self,
        *,
        page_bytes: bytes,
        page_number: int,
        task_kind: str,
        timeout_seconds: float,
    ) -> BankStatementPageOcrResult: ...


PageSplitter = Callable[[bytes], Sequence[bytes]]


@overload
def run_ocr_on_scanned_pdf(
    pdf_bytes: bytes,
    max_pages: int = DEFAULT_MAX_PAGES,
    *,
    provider: BankStatementScanProvider | None = None,
    page_splitter: PageSplitter | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    warning_sink: MutableSequence[dict[str, object]] | None = None,
) -> BankStatementOcrFallbackResult | None:
    ...


@overload
def run_ocr_on_scanned_pdf(
    *,
    file_text: str | None,
    file_name: str | None,
    mime_type: str | None,
    source_file_path: str | None,
) -> OcrFallbackResult:
    ...


def run_ocr_on_scanned_pdf(
    pdf_bytes: bytes | None = None,
    max_pages: int = DEFAULT_MAX_PAGES,
    *,
    file_text: str | None = None,
    file_name: str | None = None,
    mime_type: str | None = None,
    source_file_path: str | None = None,
    provider: BankStatementScanProvider | None = None,
    page_splitter: PageSplitter | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    warning_sink: MutableSequence[dict[str, object]] | None = None,
) -> BankStatementOcrFallbackResult | OcrFallbackResult | None:
    if pdf_bytes is not None:
        return _run_ocr_on_pdf_bytes(
            pdf_bytes,
            max_pages=max_pages,
            provider=provider,
            page_splitter=page_splitter,
            monotonic=monotonic,
            timeout_seconds=timeout_seconds,
            warning_sink=warning_sink,
        )

    return _run_ocr_on_scanned_pdf_for_service(
        file_text=file_text,
        file_name=file_name,
        mime_type=mime_type,
        source_file_path=source_file_path,
    )


def _run_ocr_on_pdf_bytes(
    pdf_bytes: bytes,
    max_pages: int = DEFAULT_MAX_PAGES,
    *,
    provider: BankStatementScanProvider | None = None,
    page_splitter: PageSplitter | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    warning_sink: MutableSequence[dict[str, object]] | None = None,
) -> BankStatementOcrFallbackResult | None:
    # 该函数是银行流水扫描 PDF 的唯一 fallback 入口。它只产出 raw OCR
    # 文本和 provider 运行元数据，不调用 invoice 业务链路、不写 confirmed values，
    # 也不把“抽到文本”解释成业务可信。
    warnings = warning_sink if warning_sink is not None else []
    if max_pages <= 0:
        warnings.append({"code": "invalid_max_pages", "max_pages": max_pages})
        return None

    effective_provider = provider or _resolve_default_provider(warnings)
    if effective_provider is None:
        return None

    page_bytes_list = list(
        _split_pdf_pages(
            pdf_bytes,
            page_splitter=page_splitter,
            warnings=warnings,
        )
    )
    if not page_bytes_list:
        warnings.append({"code": "pdf_has_no_pages"})
        return None

    if len(page_bytes_list) > max_pages:
        warnings.append(
            {
                "code": "max_pages_truncated",
                "max_pages": max_pages,
                "pages_detected": len(page_bytes_list),
            }
        )
    selected_pages = page_bytes_list[:max_pages]

    started_at = monotonic()
    last_timestamp = started_at
    text_per_page: list[str] = []
    confidences: list[float] = []
    pages_attempted = 0

    for page_index, page_bytes in enumerate(selected_pages, start=1):
        now = monotonic()
        last_timestamp = now
        elapsed_seconds = max(0.0, now - started_at)
        if elapsed_seconds >= timeout_seconds:
            warnings.append(
                {
                    "code": "ocr_timeout",
                    "timeout_seconds": float(timeout_seconds),
                    "page_number": page_index,
                }
            )
            break

        pages_attempted += 1
        remaining_timeout = max(0.0, timeout_seconds - elapsed_seconds)
        try:
            page_result = effective_provider.extract_text_from_pdf_page(
                page_bytes=page_bytes,
                page_number=page_index,
                task_kind=BANK_STATEMENT_SCAN_TASK_KIND,
                timeout_seconds=remaining_timeout,
            )
            last_timestamp = monotonic()
            if max(0.0, last_timestamp - started_at) >= timeout_seconds:
                warnings.append(
                    {
                        "code": "ocr_timeout",
                        "timeout_seconds": float(timeout_seconds),
                        "page_number": page_index,
                    }
                )
                break
        except OcrProviderError as exc:
            _append_provider_warning(
                warnings,
                page_number=page_index,
                provider=effective_provider,
                exc=exc,
            )
            continue
        except Exception as exc:  # noqa: BLE001
            # OCR fallback 失败不能穿透到 parser/router 调用方。未知异常统一收口
            # 为 page-level warning，让其他页仍可继续尝试，全部失败时再返回 `None`。
            warnings.append(
                {
                    "code": "page_ocr_failed",
                    "page_number": page_index,
                    "provider": _provider_name(effective_provider),
                    "error_code": "provider_call_failed",
                    "error_type": type(exc).__name__,
                }
            )
            continue

        text = _page_text(page_result)
        if text is None:
            warnings.append(
                {
                    "code": "page_ocr_empty_text",
                    "page_number": page_index,
                    "provider": _provider_name(effective_provider),
                }
            )
            continue

        text_per_page.append(text)
        confidence = _page_confidence(page_result)
        if confidence is not None:
            confidences.append(confidence)

    if not text_per_page:
        return None

    return {
        "text_per_page": text_per_page,
        "ocr_provider": _provider_name(effective_provider),
        "ocr_latency_ms": max(0, int((last_timestamp - started_at) * 1000)),
        "ocr_confidence": _average_confidence(confidences),
        "warnings": list(warnings),
        "pages_attempted": pages_attempted,
        "pages_succeeded": len(text_per_page),
        "task_kind": BANK_STATEMENT_SCAN_TASK_KIND,
    }


def _run_ocr_on_scanned_pdf_for_service(
    *,
    file_text: str | None,
    file_name: str | None,
    mime_type: str | None,
    source_file_path: str | None,
) -> OcrFallbackResult:
    # service-facing 入口把“配置关闭 / provider 失败 / 抽空”统一压成
    # `OcrFallbackResult`，让 bank_statement_service 可以安全决定是否保留
    # `SCANNED_PDF_DETECTED`。这里仍只产生 raw OCR 文本，不写回 source_file。
    trace: dict[str, object] = {
        "file_name_provided": bool(file_name),
        "mime_type": mime_type,
        "source_file_path_provided": bool(source_file_path),
    }
    warnings: list[dict[str, object]] = []
    effective_provider = _resolve_default_provider(warnings)
    provider_name = _provider_name_from_provider_or_warnings(effective_provider, warnings)
    trace["provider"] = provider_name
    if effective_provider is None:
        trace["warnings"] = list(warnings)
        return OcrFallbackResult(
            extracted_text=None,
            pages_processed=0,
            provider=provider_name,
            error_code=_service_error_code_from_warnings(warnings),
            trace=trace,
        )

    loaded_pdf_bytes, load_error_code, load_trace = _load_service_pdf_bytes(
        file_text=file_text,
        source_file_path=source_file_path,
    )
    trace.update(load_trace)
    if loaded_pdf_bytes is None:
        return OcrFallbackResult(
            extracted_text=None,
            pages_processed=0,
            provider=provider_name,
            error_code=load_error_code or "missing_pdf_bytes",
            trace=trace,
        )

    try:
        result = _run_ocr_on_pdf_bytes(
            loaded_pdf_bytes,
            provider=effective_provider,
            warning_sink=warnings,
        )
    except Exception as exc:  # noqa: BLE001
        # provider 适配层不能把外部依赖异常穿透给 service。未知异常
        # 只作为 trace 诊断返回，后续仍由 checker 以扫描 PDF 文件质量失败收口。
        trace["error_type"] = type(exc).__name__
        trace["warnings"] = list(warnings)
        return OcrFallbackResult(
            extracted_text=None,
            pages_processed=0,
            provider=provider_name,
            error_code="provider_exception",
            trace=trace,
        )

    if result is None:
        trace["warnings"] = list(warnings)
        return OcrFallbackResult(
            extracted_text=None,
            pages_processed=_pages_processed_from_warnings(warnings),
            provider=provider_name,
            error_code=_service_error_code_from_warnings(warnings),
            trace=trace,
        )

    trace.update(
        {
            "provider": result["ocr_provider"],
            "pages_attempted": result["pages_attempted"],
            "pages_succeeded": result["pages_succeeded"],
            "ocr_latency_ms": result["ocr_latency_ms"],
            "ocr_confidence": result["ocr_confidence"],
        }
    )
    if result["warnings"]:
        trace["warnings"] = list(result["warnings"])

    extracted_text = _join_ocr_text_pages(result["text_per_page"])
    if extracted_text.strip() == "":
        return OcrFallbackResult(
            extracted_text=None,
            pages_processed=result["pages_succeeded"],
            provider=result["ocr_provider"],
            error_code="empty_extracted_text",
            trace=trace,
        )

    return OcrFallbackResult(
        extracted_text=extracted_text,
        pages_processed=result["pages_succeeded"],
        provider=result["ocr_provider"],
        error_code=None,
        trace=trace,
    )


def _load_service_pdf_bytes(
    *,
    file_text: str | None,
    source_file_path: str | None,
) -> tuple[bytes | None, str | None, dict[str, object]]:
    # service 调用通常只有文本探针，worker 后续若传入临时 PDF 路径则优先读取。
    # trace 只记录输入来源和错误类型，不记录真实路径或文件内容，避免诊断字段泄露流水数据。
    if source_file_path:
        try:
            return (
                Path(source_file_path).read_bytes(),
                None,
                {"input_source": "source_file_path"},
            )
        except OSError as exc:
            return (
                None,
                "source_file_read_failed",
                {"input_source": "source_file_path", "read_error_type": type(exc).__name__},
            )

    if file_text is not None and file_text != "":
        return file_text.encode("utf-8"), None, {"input_source": "file_text"}

    return None, "missing_pdf_bytes", {"input_source": "missing"}


def _service_error_code_from_warnings(warnings: Sequence[Mapping[str, object]]) -> str:
    # 旧 bytes 版 fallback 通过 warning list 表达失败；service-facing 结果
    # 需要稳定的单一 error_code，供 payload 和后续 reviewer/telemetry 任务复核。
    if not warnings:
        return "empty_extracted_text"

    for warning in warnings:
        code = str(warning.get("code") or "")
        if code == "ocr_timeout":
            return "provider_timeout"
        if code == "ocr_provider_unavailable":
            error_code = warning.get("error_code")
            if isinstance(error_code, str) and error_code:
                return error_code
            return "provider_disabled"
        if code == "page_ocr_empty_text":
            return "empty_extracted_text"

    last_warning = warnings[-1]
    error_code = last_warning.get("error_code")
    if isinstance(error_code, str) and error_code:
        return error_code

    last_code = last_warning.get("code")
    return str(last_code) if isinstance(last_code, str) and last_code else "empty_extracted_text"


def _pages_processed_from_warnings(warnings: Sequence[Mapping[str, object]]) -> int:
    # 当所有页面都失败时，旧结果没有 pages_attempted 字段可读。
    # 这里仅从 warning 的页码估算已尝试范围，用于 trace，不参与业务判定。
    page_numbers = [
        page_number
        for warning in warnings
        for page_number in [warning.get("page_number")]
        if isinstance(page_number, int)
    ]
    return max(page_numbers, default=0)


def _join_ocr_text_pages(text_per_page: Sequence[str]) -> str:
    # 为现有 PDF 文本 parser 保留页边界标记；parser 会跳过该标记行，
    # 同时审计 trace 不包含这些文本，避免把 OCR 全文塞进诊断元数据。
    return "\n".join(
        f"--- PAGE {index} ---\n{page.strip()}"
        for index, page in enumerate(text_per_page, start=1)
        if page.strip()
    )


class GeminiBankStatementScanProvider:
    def __init__(self, config: OcrProviderConfig) -> None:
        self._config = config
        self.provider_name = config.provider

    def extract_text_from_pdf_page(
        self,
        *,
        page_bytes: bytes,
        page_number: int,
        task_kind: str,
        timeout_seconds: float,
    ) -> BankStatementPageOcrResult:
        # 默认 provider 复用 invoice OCR 的 provider config，但 prompt/schema
        # 固定为银行流水“纯文本抽取”。这里不进入 invoice parser/checker，也不修改通用
        # provider 抽象；如果 Gemini 或依赖不可用，上层会把异常收口成人工复核。
        client = _build_gemini_client(self._config.api_key, timeout_seconds=timeout_seconds)
        with tempfile.NamedTemporaryFile(suffix=f"-page-{page_number}.pdf") as page_file:
            page_file.write(page_bytes)
            page_file.flush()
            uploaded_file = client.files.upload(file=str(Path(page_file.name)))
            prompt = _build_page_prompt(task_kind=task_kind, page_number=page_number)
            response = client.models.generate_content(
                model=self._config.model,
                contents=[uploaded_file, prompt],
                config=_build_generation_config(),
            )
        payload = _response_payload(response)
        text = _payload_text(payload)
        confidence = _payload_confidence(payload)
        result: BankStatementPageOcrResult = {
            "text": text,
            "provider": self.provider_name,
        }
        if confidence is not None:
            result["confidence"] = confidence
        return result


class _StaticBankStatementScanProvider:
    def __init__(self, *, provider_name: str, page_text: str | None) -> None:
        self.provider_name = provider_name
        self._page_text = page_text

    def extract_text_from_pdf_page(
        self,
        *,
        page_bytes: bytes,
        page_number: int,
        task_kind: str,
        timeout_seconds: float,
    ) -> BankStatementPageOcrResult:
        # fake provider 只服务本地 deterministic 测试和回归验证。
        # 它不读取外部网络、不写数据库，返回的文本仍会走 parser/checker 信任边界。
        if self._page_text is None:
            return {"text": "", "provider": self.provider_name, "confidence": None}
        return {
            "text": self._page_text,
            "provider": self.provider_name,
            "confidence": 0.99,
            "latency_ms": 0,
        }


def _resolve_default_provider(
    warnings: MutableSequence[dict[str, object]],
) -> BankStatementScanProvider | None:
    provider = (_env_value(os.environ, BANK_OCR_PROVIDER_ENV) or DISABLED_PROVIDER).casefold()
    if provider == DISABLED_PROVIDER:
        warnings.append(
            {
                "code": "ocr_provider_unavailable",
                "provider": DISABLED_PROVIDER,
                "error_code": "provider_disabled",
            }
        )
        return None
    if provider == FAKE_SUCCESS_PROVIDER:
        return _StaticBankStatementScanProvider(
            provider_name=FAKE_SUCCESS_PROVIDER,
            page_text="\n".join(
                [
                    "2024-03-15 CARD SHOP -12.34 EUR",
                    "2024-03-16 CLIENT PAYMENT 200.00 EUR",
                ]
            ),
        )
    if provider == FAKE_NULL_PROVIDER:
        return _StaticBankStatementScanProvider(
            provider_name=FAKE_NULL_PROVIDER,
            page_text=None,
        )
    if provider == ANTHROPIC_PROVIDER:
        warnings.append(
            {
                "code": "ocr_provider_unavailable",
                "provider": ANTHROPIC_PROVIDER,
                "error_code": "provider_unavailable",
            }
        )
        return None
    if provider != GEMINI_PROVIDER:
        warnings.append(
            {
                "code": "ocr_provider_unavailable",
                "provider": provider,
                "error_code": "unsupported_provider",
            }
        )
        return None

    api_key = _env_value(os.environ, "GEMINI_API_KEY") or _env_value(os.environ, "GOOGLE_API_KEY")
    if api_key is None:
        warnings.append(
            {
                "code": "ocr_provider_unavailable",
                "provider": GEMINI_PROVIDER,
                "error_code": "provider_unavailable",
            }
        )
        return None
    config = OcrProviderConfig(
        provider=GEMINI_PROVIDER,
        api_key=api_key,
        model=(
            _env_value(os.environ, BANK_OCR_MODEL_ENV)
            or _env_value(os.environ, "OCR_GEMINI_MODEL")
            or "gemini-3-flash-preview"
        ),
    )
    return GeminiBankStatementScanProvider(config)


def _env_value(environ: Mapping[str, str], key: str) -> str | None:
    value = environ.get(key)
    if value is None:
        return None
    normalized_value = value.strip()
    return normalized_value or None


def _provider_name_from_provider_or_warnings(
    provider: BankStatementScanProvider | None,
    warnings: Sequence[Mapping[str, object]],
) -> str:
    if provider is not None:
        return _provider_name(provider)
    for warning in warnings:
        raw_provider = warning.get("provider")
        if isinstance(raw_provider, str) and raw_provider:
            return raw_provider
    return DISABLED_PROVIDER


def _split_pdf_pages(
    pdf_bytes: bytes,
    *,
    page_splitter: PageSplitter | None,
    warnings: MutableSequence[dict[str, object]],
) -> Sequence[bytes]:
    if page_splitter is not None:
        return page_splitter(pdf_bytes)

    pypdf_pages = _split_pdf_pages_with_pypdf(pdf_bytes)
    if pypdf_pages is not None:
        return pypdf_pages

    page_count = _detect_pdf_page_count_from_markers(pdf_bytes)
    if page_count > 0:
        # 当前 backend 依赖没有声明 PDF page writer/rasterizer。为了仍然保证
        # max_pages 和 page-level warning 语义，默认路径按 PDF `/Type /Page` marker 估算页数，
        # 每次把整份 PDF 连同 page_number 交给 provider，请 provider 抽取指定页文本。
        return [pdf_bytes for _ in range(page_count)]

    # 无法判断页数时只做单次保守 OCR，并通过 warning 明确暴露该降级；
    # 这避免把 unknown-page PDF 伪装成已完成多页 page-level fallback。
    warnings.append({"code": "pdf_page_count_unavailable", "fallback": "whole_pdf_single_page"})
    return [pdf_bytes] if pdf_bytes else []


def _split_pdf_pages_with_pypdf(pdf_bytes: bytes) -> list[bytes] | None:
    try:
        pypdf_module = importlib.import_module("pypdf")
    except ModuleNotFoundError:
        return None

    try:
        reader = pypdf_module.PdfReader(BytesIO(pdf_bytes))
        pages: list[bytes] = []
        for page in reader.pages:
            writer = pypdf_module.PdfWriter()
            writer.add_page(page)
            output = BytesIO()
            writer.write(output)
            pages.append(output.getvalue())
        return pages
    except Exception:  # noqa: BLE001
        return None


def _detect_pdf_page_count_from_markers(pdf_bytes: bytes) -> int:
    return len(re.findall(rb"/Type\s*/Page\b", pdf_bytes))


def _append_provider_warning(
    warnings: MutableSequence[dict[str, object]],
    *,
    page_number: int,
    provider: BankStatementScanProvider,
    exc: OcrProviderError,
) -> None:
    warnings.append(
        {
            "code": "page_ocr_failed",
            "page_number": page_number,
            "provider": exc.provider or _provider_name(provider),
            "error_code": exc.error_code,
        }
    )


def _page_text(page_result: Mapping[str, object]) -> str | None:
    value = page_result.get("text")
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _page_confidence(page_result: Mapping[str, object]) -> float | None:
    value = page_result.get("confidence")
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _average_confidence(confidences: Sequence[float]) -> float | None:
    if not confidences:
        return None
    return round(sum(confidences) / len(confidences), 4)


def _provider_name(provider: BankStatementScanProvider) -> str:
    return str(getattr(provider, "provider_name", "unknown") or "unknown")


def _build_gemini_client(api_key: str, *, timeout_seconds: float) -> Any:
    try:
        genai_module = importlib.import_module("google.genai")
    except ModuleNotFoundError as exc:
        raise OcrProviderError(
            provider=GEMINI_PROVIDER,
            error_code="provider_unavailable",
            message="google-genai is required for bank statement OCR fallback.",
        ) from exc

    client_class = cast(Any, vars(genai_module)["Client"])
    return client_class(
        api_key=api_key,
        http_options={"timeout": _timeout_milliseconds(timeout_seconds)},
    )


def _timeout_milliseconds(timeout_seconds: float) -> int:
    return max(1, int(timeout_seconds * 1000))


def _build_generation_config() -> object:
    try:
        types_module = importlib.import_module("google.genai.types")
    except ModuleNotFoundError:
        return {
            "response_mime_type": "application/json",
            "response_json_schema": BANK_STATEMENT_OCR_SCHEMA,
        }

    config_class = cast(Any, vars(types_module)["GenerateContentConfig"])
    return config_class(
        response_mime_type="application/json",
        response_json_schema=BANK_STATEMENT_OCR_SCHEMA,
    )


def _build_page_prompt(*, task_kind: str, page_number: int) -> str:
    return (
        f"task_kind={task_kind}\n"
        f"page_number={page_number}\n\n"
        f"{BANK_STATEMENT_OCR_PROMPT}"
    )


def _response_payload(response: object) -> Mapping[str, object]:
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, Mapping):
        return cast(Mapping[str, object], parsed)

    text = getattr(response, "text", None)
    if not isinstance(text, str) or not text.strip():
        raise OcrProviderError(
            provider=GEMINI_PROVIDER,
            error_code="invalid_json",
            message="Bank statement OCR response did not contain text.",
        )

    stripped_text = text.strip()
    try:
        payload = json.loads(stripped_text)
    except json.JSONDecodeError:
        return {"text": stripped_text, "confidence": None}
    if not isinstance(payload, Mapping):
        raise OcrProviderError(
            provider=GEMINI_PROVIDER,
            error_code="invalid_json",
            message="Bank statement OCR response JSON must be an object.",
        )
    return cast(Mapping[str, object], payload)


def _payload_text(payload: Mapping[str, object]) -> str:
    value = payload.get("text")
    if not isinstance(value, str) or not value.strip():
        raise OcrProviderError(
            provider=GEMINI_PROVIDER,
            error_code="empty_text",
            message="Bank statement OCR response did not contain usable text.",
        )
    return value.strip()


def _payload_confidence(payload: Mapping[str, object]) -> float | None:
    value = payload.get("confidence")
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None
