from __future__ import annotations

import importlib
import mimetypes
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Protocol, cast

from keeya_skills.ingestion.invoice_response_normalizer import (
    INVOICE_FIELD_SCHEMA,
    InvoiceResponseNormalizationError,
    invoice_values_from_response,
    redacted_response_summary,
)
from keeya_skills.ingestion.ocr_provider import (
    GEMINI_DEFAULT_MODEL,
    InvoiceOcrProviderResult,
    OcrProviderConfig,
    OcrProviderError,
)
from keeya_skills.llm_debug_logging import log_llm_request, log_llm_response

TRANSIENT_STATUS_CODES = {429, 502, 504}
TRANSIENT_BACKOFF_SECONDS = (2.0, 4.0, 8.0)
RETRIABLE_RESPONSE_ERROR_CODES = {"invalid_json", "invalid_schema"}
MAX_RESPONSE_VALIDATION_RETRY_COUNT = 3
INLINE_UPLOAD_FALLBACK_MAX_BYTES = 10 * 1024 * 1024
INLINE_UPLOAD_FALLBACK_ERROR_TOKENS = (
    "timeout",
    "timed out",
    "connection",
    "network",
    "reset by peer",
)
PDF_IMAGE_FALLBACK_MAX_PAGES = 3
PDF_IMAGE_FALLBACK_SCALE = 2.0

# 中文注释：Gemini 只产出 OCR 候选值。欧洲市场下 prompt 必须要求模型保留
# tax jurisdiction 不确定性，不能因为历史样例里有法国票据就默认套用法国 TVA。
GEMINI_INVOICE_PROMPT = """\
Extract invoice OCR fields from the attached preprocessed voucher document, image, or PDF.
Return JSON only. Use null for unclear fields, including supplier_name. Do not infer missing values.
This is a pre-confirmation extraction candidate; never produce confirmed values.
Use European VAT wording. Do not default tax jurisdiction to France; keep country
or tax jurisdiction null unless it is visible in the source or trusted metadata.
Extract visible invoice line-item rows into line_items with description, quantity,
unit_price, amount, and tva_rate when present. Exclude subtotal, tax, PVN/TVA/VAT,
total, and payment rows.
"""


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


def extract_invoice_ocr_with_gemini(
    *,
    file_path: Path,
    config: OcrProviderConfig,
    client: GeminiClient | None = None,
    sleep: Callable[[float], None] = time.sleep,
    prompt_text: str | None = None,
    preprocessing_metadata: Mapping[str, object] | None = None,
) -> InvoiceOcrProviderResult:
    if not file_path.is_file():
        raise OcrProviderError(
            provider="gemini",
            error_code="missing_preprocessed_file",
            message="Gemini OCR input file does not exist.",
        )

    gemini_client = (
        client
        if client is not None
        else _build_client(config.api_key, timeout_seconds=config.timeout_seconds)
    )
    # 中文注释：Gemini OCR 不是单个推理接口，正式推理前还会先走一次文件上传。
    # 用户要求排查“调用了哪个接口、入参是什么、接口回了什么”时，如果只记录
    # generate_content 而不记录 upload，就无法区分“模型没理解图片”和“文件根本没传上去”。
    upload_debug_call_id = log_llm_request(
        call_site="ocr.gemini_invoice.upload",
        provider="gemini",
        model=None,
        request={
            "sdk_method": "google.genai.files.upload",
            "file": str(file_path),
        },
    )
    try:
        uploaded_file = gemini_client.files.upload(file=str(file_path))
    except Exception as exc:
        log_llm_response(
            call_id=upload_debug_call_id,
            call_site="ocr.gemini_invoice.upload",
            provider="gemini",
            model=None,
            response={
                "sdk_method": "google.genai.files.upload",
                "error_type": type(exc).__name__,
                "status_code": _status_code_from_exception(exc),
            },
        )
        # 中文注释：真实链路里 files.upload 偶发 ReadTimeout 时，Gemini 并没有进入
        # generate_content；如果这里直接失败，下游 checker 只能看到空字段，并误报成
        # 核心字段缺失。对小型 PDF/图片改走 inline bytes，是 provider 层的同次恢复，
        # 不改变后续 normalizer/checker 的可信边界，也不把候选字段晋升为确认值。
        if not _should_use_inline_upload_fallback(exc):
            raise _classify_generation_error(exc) from exc
        document_parts = _build_pdf_image_fallback_parts(
            file_path,
            fallback_reason="upload_error",
            trigger_error=exc,
        )
        pdf_image_fallback_used = document_parts is not None
        if document_parts is None:
            document_parts = [_build_inline_upload_fallback_part(file_path, upload_error=exc)]
            inline_fallback_used = True
        else:
            inline_fallback_used = False
        upload_succeeded = False
    else:
        document_parts = [uploaded_file]
        inline_fallback_used = False
        pdf_image_fallback_used = False
        upload_succeeded = True
    if upload_succeeded:
        log_llm_response(
            call_id=upload_debug_call_id,
            call_site="ocr.gemini_invoice.upload",
            provider="gemini",
            model=None,
            response=_loggable_gemini_upload(uploaded_file),
        )
    prompt = _build_prompt(prompt_text)
    contents: list[object] = [*document_parts, prompt]
    generation_config = _build_generation_config()
    invalid_json_retry_count = 0
    invalid_schema_retry_count = 0
    transient_retry_count = 0

    # Gemini 是外部 OCR provider，所有重试都限制在 provider 层。
    # 返回值只转换成 OCR 候选字段，后续可信判断仍交给现有 normalization/checker。
    while True:
        # 中文注释：Gemini SDK 不暴露 HTTP request 对象，这里记录可复现的
        # provider 输入摘要：模型、上传文件句柄、prompt 和生成配置。文件字节和
        # API key 不进入该结构，避免 OCR 调试日志保存原始凭证二进制。
        debug_call_id = log_llm_request(
            call_site="ocr.gemini_invoice",
            provider="gemini",
            model=config.model,
            request={
                "sdk_method": "google.genai.models.generate_content",
                "model": config.model,
                "contents": _loggable_generation_contents(contents),
                "config": generation_config,
                "retry_state": {
                    "invalid_json_retry_count": invalid_json_retry_count,
                    "invalid_schema_retry_count": invalid_schema_retry_count,
                    "transient_retry_count": transient_retry_count,
                },
            },
        )
        try:
            response = gemini_client.models.generate_content(
                model=config.model,
                contents=contents,
                config=generation_config,
            )
        except Exception as exc:
            log_llm_response(
                call_id=debug_call_id,
                call_site="ocr.gemini_invoice",
                provider="gemini",
                model=config.model,
                response={
                    "error_type": type(exc).__name__,
                    "status_code": _status_code_from_exception(exc),
                },
            )
            provider_error = _classify_generation_error(exc)
            if not pdf_image_fallback_used and _should_use_pdf_image_fallback(
                file_path,
                exc,
            ):
                rendered_parts = _build_pdf_image_fallback_parts(
                    file_path,
                    fallback_reason="generation_error",
                    trigger_error=exc,
                )
                if rendered_parts is not None:
                    contents = [*rendered_parts, prompt]
                    pdf_image_fallback_used = True
                    continue
            if provider_error.transient and transient_retry_count < len(TRANSIENT_BACKOFF_SECONDS):
                sleep(TRANSIENT_BACKOFF_SECONDS[transient_retry_count])
                transient_retry_count += 1
                continue
            raise provider_error from exc
        log_llm_response(
            call_id=debug_call_id,
            call_site="ocr.gemini_invoice",
            provider="gemini",
            model=config.model,
            response=_loggable_gemini_response(response),
        )

        try:
            raw_values = _invoice_values_from_response(response)
        except OcrProviderError as exc:
            # 中文注释：Gemini 偶发返回非 JSON 或 schema 类型漂移，尤其在扫描 PDF 上更明显。
            # 这里只重试 provider 响应格式错误，不改变文件输入和 prompt，
            # 也不把失败响应晋升为业务事实。
            if (
                exc.error_code in RETRIABLE_RESPONSE_ERROR_CODES
                and invalid_json_retry_count + invalid_schema_retry_count
                < MAX_RESPONSE_VALIDATION_RETRY_COUNT
            ):
                if exc.error_code == "invalid_json":
                    invalid_json_retry_count += 1
                else:
                    invalid_schema_retry_count += 1
                continue
            raise

        return InvoiceOcrProviderResult(
            provider="gemini",
            model=config.model,
            raw_values=raw_values,
            metadata=_build_metadata(
                model=config.model,
                invalid_json_retry_count=invalid_json_retry_count,
                invalid_schema_retry_count=invalid_schema_retry_count,
                transient_retry_count=transient_retry_count,
                preprocessing_metadata=preprocessing_metadata,
                inline_upload_fallback_used=inline_fallback_used,
                pdf_image_fallback_used=pdf_image_fallback_used,
            ),
        )


def _loggable_gemini_response(response: object) -> dict[str, object]:
    # 中文注释：LLM debug 日志只能说明 provider 返回了什么形态和字段集合，
    # 不能把完整 OCR 值写进日志。供应商名、金额、发票号等业务内容只进入
    # raw_values -> checker/persistence 的受控路径。
    return {
        "response_type": type(response).__name__,
        "redacted_summary": redacted_response_summary(response),
    }


def _loggable_gemini_upload(uploaded_file: object) -> dict[str, object]:
    # 中文注释：上传阶段只记录“文件引用长什么样”，不记录原始字节。
    # Gemini SDK 真实返回对象可能是 dict，也可能是带属性的 File 对象，因此这里
    # 统一抽取 name/uri/mime 等可审计字段，保证调试日志稳定可读。
    if isinstance(uploaded_file, Mapping):
        payload = {str(key): value for key, value in uploaded_file.items()}
        payload["uploaded_file_type"] = type(uploaded_file).__name__
        return payload

    upload_payload: dict[str, object] = {"uploaded_file_type": type(uploaded_file).__name__}
    for field_name in ("name", "display_name", "uri", "mime_type", "state"):
        value = getattr(uploaded_file, field_name, None)
        if value is not None:
            upload_payload[field_name] = value
    if len(upload_payload) == 1:
        upload_payload["repr"] = repr(uploaded_file)
    return upload_payload


def _build_client(api_key: str, *, timeout_seconds: float) -> GeminiClient:
    try:
        genai_module = importlib.import_module("google.genai")
    except ModuleNotFoundError as exc:
        raise OcrProviderError(
            provider="gemini",
            error_code="provider_unavailable",
            message="google-genai is required for Gemini OCR provider.",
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
            "response_json_schema": INVOICE_FIELD_SCHEMA,
        }

    config_class = cast(Callable[..., object], vars(types_module)["GenerateContentConfig"])
    return config_class(
        response_mime_type="application/json",
        response_json_schema=INVOICE_FIELD_SCHEMA,
    )


class _RedactedInlineData:
    def __init__(self, *, data: bytes, mime_type: str) -> None:
        self.data = data
        self.mime_type = mime_type

    def __repr__(self) -> str:
        return (
            f"_RedactedInlineData(mime_type={self.mime_type!r}, "
            f"size_bytes={len(self.data)})"
        )


class _RedactedInlineFallbackPart:
    def __init__(self, *, data: bytes, mime_type: str) -> None:
        self.inline_data = _RedactedInlineData(data=data, mime_type=mime_type)

    def __repr__(self) -> str:
        return f"_RedactedInlineFallbackPart(inline_data={self.inline_data!r})"


@dataclass(frozen=True, slots=True)
class _RenderedPdfPage:
    page_number: int
    data: bytes
    mime_type: str


def _should_use_inline_upload_fallback(exc: Exception) -> bool:
    status_code = _status_code_from_exception(exc)
    if status_code in TRANSIENT_STATUS_CODES:
        return True

    error_text = f"{type(exc).__name__} {exc}".casefold()
    return any(token in error_text for token in INLINE_UPLOAD_FALLBACK_ERROR_TOKENS)


def _should_use_pdf_image_fallback(file_path: Path, exc: Exception) -> bool:
    if file_path.suffix.casefold() != ".pdf":
        return False
    return _should_use_inline_upload_fallback(exc)


def _build_inline_upload_fallback_part(file_path: Path, *, upload_error: Exception) -> object:
    file_size = file_path.stat().st_size
    if file_size > INLINE_UPLOAD_FALLBACK_MAX_BYTES:
        raise OcrProviderError(
            provider="gemini",
            error_code="provider_call_failed",
            message="Gemini OCR upload failed and inline fallback input is too large.",
            status_code=_status_code_from_exception(upload_error),
        ) from upload_error

    mime_type = _mime_type_from_path(file_path)
    # 中文注释：inline fallback 的日志只说明“用哪个文件大小和 MIME 进入兜底路径”，
    # 不记录文件字节、OCR 原文或 API key。真正的 OCR 候选值仍只通过 provider 返回值
    # 进入 normalizer，避免调试日志变成业务数据副本。
    log_llm_request(
        call_site="ocr.gemini_invoice.inline_fallback",
        provider="gemini",
        model=None,
        request={
            "sdk_method": "google.genai.types.Part.from_bytes",
            "file": str(file_path),
            "mime_type": mime_type,
            "file_size_bytes": file_size,
            "upload_error_type": type(upload_error).__name__,
            "upload_status_code": _status_code_from_exception(upload_error),
        },
    )
    data = file_path.read_bytes()
    try:
        return _inline_part_from_bytes(data=data, mime_type=mime_type)
    except Exception as exc:
        raise _classify_generation_error(upload_error) from exc


def _build_pdf_image_fallback_parts(
    file_path: Path,
    *,
    fallback_reason: str,
    trigger_error: Exception,
) -> list[object] | None:
    if file_path.suffix.casefold() != ".pdf":
        return None
    rendered_pages = _render_pdf_pages_to_jpeg_bytes(file_path)
    if not rendered_pages:
        return None
    rendered_total_bytes = sum(len(page.data) for page in rendered_pages)
    if rendered_total_bytes > INLINE_UPLOAD_FALLBACK_MAX_BYTES:
        return None

    # 中文注释：Gemini 对扫描 PDF 的文件上传/inline PDF 偶发超时；同一页渲染成
    # JPEG 后可稳定走视觉模型。该兜底只改变 provider 输入形态，仍把模型输出当
    # raw OCR 候选进入 normalizer/checker，不新增确认值或任务状态语义。
    log_llm_request(
        call_site="ocr.gemini_invoice.pdf_image_fallback",
        provider="gemini",
        model=None,
        request={
            "sdk_method": "pypdfium2.render_page_to_jpeg_inline_part",
            "file": str(file_path),
            "fallback_reason": fallback_reason,
            "trigger_error_type": type(trigger_error).__name__,
            "trigger_status_code": _status_code_from_exception(trigger_error),
            "page_count": len(rendered_pages),
            "max_pages": PDF_IMAGE_FALLBACK_MAX_PAGES,
            "rendered_total_bytes": rendered_total_bytes,
            "rendered_pages": [
                {
                    "page_number": page.page_number,
                    "mime_type": page.mime_type,
                    "size_bytes": len(page.data),
                }
                for page in rendered_pages
            ],
        },
    )
    return [
        _inline_part_from_bytes(data=page.data, mime_type=page.mime_type)
        for page in rendered_pages
    ]


def _render_pdf_pages_to_jpeg_bytes(file_path: Path) -> tuple[_RenderedPdfPage, ...]:
    try:
        pdfium_module = importlib.import_module("pypdfium2")
    except ModuleNotFoundError:
        return ()

    pdf_document: object | None = None
    try:
        pdf_document = pdfium_module.PdfDocument(file_path)
        page_count = min(len(pdf_document), PDF_IMAGE_FALLBACK_MAX_PAGES)
        rendered_pages: list[_RenderedPdfPage] = []
        for page_index in range(page_count):
            page = pdf_document[page_index]
            try:
                image = page.render(scale=PDF_IMAGE_FALLBACK_SCALE).to_pil().convert("RGB")
                try:
                    buffer = BytesIO()
                    image.save(buffer, format="JPEG", quality=95)
                    rendered_pages.append(
                        _RenderedPdfPage(
                            page_number=page_index + 1,
                            data=buffer.getvalue(),
                            mime_type="image/jpeg",
                        )
                    )
                finally:
                    _close_pdf_fallback_resource(image)
            finally:
                # 中文注释：PDF 图片 fallback 是 worker 里的异常恢复路径；
                # 批量 OCR 反复触发时必须尽量释放 pdfium page 句柄，避免兜底路径
                # 解决了超时却把进程内存和文件句柄拖高。
                _close_pdf_fallback_resource(page)
        return tuple(rendered_pages)
    except Exception:
        return ()
    finally:
        if pdf_document is not None:
            _close_pdf_fallback_resource(pdf_document)


def _close_pdf_fallback_resource(resource: object) -> None:
    close = getattr(resource, "close", None)
    if not callable(close):
        return
    try:
        close()
    except Exception:
        # 中文注释：资源释放失败不应覆盖原始 OCR fallback 结果；
        # 这里只做 best-effort cleanup，真正的 provider 错误仍由调用处处理。
        return


def _inline_part_from_bytes(*, data: bytes, mime_type: str) -> object:
    try:
        types_module = importlib.import_module("google.genai.types")
    except ModuleNotFoundError:
        return _RedactedInlineFallbackPart(data=data, mime_type=mime_type)

    part_class = cast(Any, vars(types_module).get("Part"))
    from_bytes = getattr(part_class, "from_bytes", None)
    if not callable(from_bytes):
        return _RedactedInlineFallbackPart(data=data, mime_type=mime_type)
    return from_bytes(data=data, mime_type=mime_type)


def _mime_type_from_path(file_path: Path) -> str:
    guessed_mime_type, _encoding = mimetypes.guess_type(file_path.name)
    if guessed_mime_type:
        return guessed_mime_type
    return "application/octet-stream"


def _loggable_generation_contents(contents: Sequence[object]) -> list[object]:
    # 中文注释：常规 upload 文件句柄可以直接进入日志；inline fallback 的 Part
    # 可能在 SDK repr 中包含原始 bytes，因此这里统一替换成大小/MIME 摘要。
    return [_loggable_generation_content(content) for content in contents]


def _loggable_generation_content(content: object) -> object:
    inline_data = getattr(content, "inline_data", None)
    if inline_data is None:
        return content

    data = _inline_data_bytes(inline_data)
    return {
        "part_type": type(content).__name__,
        "inline_data": {
            "mime_type": _inline_data_mime_type(inline_data),
            "size_bytes": len(data) if isinstance(data, (bytes, bytearray)) else None,
        },
    }


def _inline_data_mime_type(inline_data: object) -> object:
    if isinstance(inline_data, Mapping):
        return inline_data.get("mime_type")
    return getattr(inline_data, "mime_type", None)


def _inline_data_bytes(inline_data: object) -> object:
    if isinstance(inline_data, Mapping):
        return inline_data.get("data")
    return getattr(inline_data, "data", None)


def _build_prompt(prompt_text: str | None) -> str:
    if prompt_text is None:
        return GEMINI_INVOICE_PROMPT
    return f"{prompt_text}\n\n{GEMINI_INVOICE_PROMPT}"


def _invoice_values_from_response(response: object) -> dict[str, object]:
    try:
        # 中文注释：Gemini 适配器只负责把 SDK response 交给统一 normalizer。
        # 字段白名单、类型校验、document_type 映射都集中在
        # invoice_response_normalizer.py，避免 provider 文件持有业务语义。
        return invoice_values_from_response(response, require_required_keys=False)
    except InvoiceResponseNormalizationError as exc:
        raise OcrProviderError(
            provider="gemini",
            error_code=exc.reason_code,
            message=exc.safe_message,
        ) from exc


def _classify_generation_error(exc: Exception) -> OcrProviderError:
    status_code = _status_code_from_exception(exc)
    if status_code in TRANSIENT_STATUS_CODES:
        return OcrProviderError(
            provider="gemini",
            error_code="transient_provider_error",
            message=f"Gemini OCR request failed with HTTP {status_code}.",
            transient=True,
            status_code=status_code,
        )

    return OcrProviderError(
        provider="gemini",
        error_code="provider_call_failed",
        message="Gemini OCR request failed.",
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


def _build_metadata(
    *,
    model: str,
    invalid_json_retry_count: int,
    invalid_schema_retry_count: int,
    transient_retry_count: int,
    preprocessing_metadata: Mapping[str, object] | None,
    inline_upload_fallback_used: bool,
    pdf_image_fallback_used: bool,
) -> dict[str, object]:
    metadata: dict[str, object] = {
        "provider": "gemini",
        "model": model or GEMINI_DEFAULT_MODEL,
        "status": "ok",
        "source": "preprocessed_file",
        "invalid_json_retry_count": invalid_json_retry_count,
        "invalid_schema_retry_count": invalid_schema_retry_count,
        "transient_retry_count": transient_retry_count,
        "inline_upload_fallback_used": inline_upload_fallback_used,
        "pdf_image_fallback_used": pdf_image_fallback_used,
    }
    if preprocessing_metadata is not None:
        metadata["preprocessing"] = _safe_preprocessing_metadata(preprocessing_metadata)
    return metadata


def _safe_preprocessing_metadata(metadata: Mapping[str, object]) -> dict[str, object]:
    # metadata 只保留格式和质量摘要，不透传临时文件路径或 OCR 原文，
    # 防止外部 provider 接入后把本地路径、凭证内容或潜在敏感字段扩散到日志/快照。
    allowed_keys = {
        "status",
        "original_format",
        "output_format",
        "converted",
        "width",
        "height",
        "source_mime_type",
    }
    return {key: metadata[key] for key in allowed_keys if key in metadata}
