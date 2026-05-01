from collections.abc import Mapping, MutableSequence, Sequence
from pathlib import Path
from typing import Literal, TypeAlias

from keeya_skills.ingestion.bank_statement_format_sniffer import sniff
from keeya_skills.ingestion.bank_statement_parser import parse_bank_statement_text
from keeya_skills.ingestion.bank_statement_pdf_text_probe import probe_pdf_text
from keeya_skills.ingestion.bank_statement_pipeline_outcome import (
    BankStatementPipelineOutcome,
    needs_human_review_outcome,
    parsed_bank_statement_outcome,
)

DetectedFormat: TypeAlias = Literal[
    "pdf_electronic", "pdf_scanned", "csv", "ofx", "xlsx", "unknown"
]
RouterError: TypeAlias = Literal[
    "UNSUPPORTED_FORMAT",
    "SCANNED_PDF_DETECTED",
    "SCANNED_PDF_UNRECOGNIZED",
    "STATEMENT_LAYOUT_UNRECOGNIZED",
]
UpstreamError: TypeAlias = Literal["UPSTREAM_TIMEOUT", "UPSTREAM_RETRY_EXHAUSTED"]

UNSUPPORTED_FORMAT: RouterError = "UNSUPPORTED_FORMAT"
SCANNED_PDF_DETECTED: RouterError = "SCANNED_PDF_DETECTED"
SCANNED_PDF_UNRECOGNIZED: RouterError = "SCANNED_PDF_UNRECOGNIZED"
STATEMENT_LAYOUT_UNRECOGNIZED: RouterError = "STATEMENT_LAYOUT_UNRECOGNIZED"
UPSTREAM_TIMEOUT: UpstreamError = "UPSTREAM_TIMEOUT"
UPSTREAM_RETRY_EXHAUSTED: UpstreamError = "UPSTREAM_RETRY_EXHAUSTED"


def detect_bank_statement_format(
    *,
    file_name: str | None,
    file_bytes_head: bytes | None,
    file_text: str | Sequence[str] | None,
    mime_type: str | None = None,
) -> DetectedFormat | RouterError:
    detected_family = _detect_family_from_extension(file_name)
    if detected_family == "unknown" and _is_rejected_text_wrapper(
        file_name=file_name,
        mime_type=mime_type,
    ):
        # 中文注释：`.txt` / `text/plain` / QIF / TSV 不是 PRD08 白名单格式。
        # 这里在 header 嗅探前拒绝过宽包装，防止旧逻辑把任意文本继续猜成 CSV/OFX。
        return UNSUPPORTED_FORMAT
    if detected_family == "unknown":
        detected_family = _detect_family_from_header(file_bytes_head)

    if detected_family == "pdf":
        return _detect_pdf_variant(file_text)
    if detected_family == "csv":
        return "csv"
    if detected_family == "ofx":
        return "ofx"
    if detected_family == "xlsx":
        return "xlsx"
    return UNSUPPORTED_FORMAT


def route_bank_statement_pdf(
    *,
    pdf_bytes: bytes,
    pdf_text_per_page: str | Sequence[str] | None,
    source_file_id: str,
    max_ocr_pages: int = 20,
    ocr_runner: object | None = None,
) -> BankStatementPipelineOutcome:
    # 中文注释：PDF 先消费可验证 text layer；只有 text layer 不足时才把原始
    # PDF 送入大模型 OCR 兜底。兜底文本仍只作为 raw extraction，再回到
    # 银行流水 parser/checker，不能直接成为 confirmed_value 或 PRD09 真相。
    pages = _coerce_pdf_pages(pdf_text_per_page)
    if probe_pdf_text(pdf_text_per_page=pages) == "electronic":
        parse_output = parse_bank_statement_text(
            detected_format="pdf",
            file_text=_join_pdf_pages(pages),
            source_file_id=source_file_id,
        )
        return parsed_bank_statement_outcome(
            parse_output=parse_output,
            text_source="pdf_text_layer",
        )

    warnings: list[dict[str, object]] = []
    ocr_payload = _run_scanned_pdf_ocr(
        ocr_runner=ocr_runner,
        pdf_bytes=pdf_bytes,
        max_ocr_pages=max_ocr_pages,
        warning_sink=warnings,
    )
    extracted_text = _mapping_text(ocr_payload, "extracted_text")
    if extracted_text:
        parse_output = parse_bank_statement_text(
            detected_format="pdf",
            file_text=extracted_text,
            source_file_id=source_file_id,
        )
        return parsed_bank_statement_outcome(
            parse_output=parse_output,
            text_source="ocr_fallback",
            ocr_metadata=_ocr_metadata(ocr_payload),
            warnings=warnings,
        )

    return needs_human_review_outcome(
        reason=SCANNED_PDF_UNRECOGNIZED,
        warnings=warnings,
    )


def _run_scanned_pdf_ocr(
    *,
    ocr_runner: object | None,
    pdf_bytes: bytes,
    max_ocr_pages: int,
    warning_sink: MutableSequence[dict[str, object]],
) -> Mapping[str, object] | None:
    if ocr_runner is None:
        return None
    result = ocr_runner(  # type: ignore[operator]
        pdf_bytes,
        max_pages=max_ocr_pages,
        warning_sink=warning_sink,
    )
    return result if isinstance(result, Mapping) else None


def _mapping_text(payload: Mapping[str, object] | None, key: str) -> str | None:
    if payload is None:
        return None
    value = payload.get(key)
    if isinstance(value, str) and value.strip():
        return value
    return None


def _ocr_metadata(payload: Mapping[str, object] | None) -> dict[str, object] | None:
    if payload is None:
        return None
    return {
        str(key): value
        for key, value in payload.items()
        if key != "extracted_text" and value is not None
    }


def _detect_family_from_extension(
    file_name: str | None,
) -> Literal["pdf", "csv", "ofx", "xlsx", "unknown"]:
    suffix = Path(file_name or "").suffix.lower()
    if suffix == ".pdf":
        return "pdf"
    if suffix == ".csv":
        return "csv"
    if suffix == ".ofx":
        return "ofx"
    if suffix in {".xls", ".xlsx"}:
        return "xlsx"
    return "unknown"


def _detect_family_from_header(
    file_bytes_head: bytes | None,
) -> Literal["pdf", "ofx", "xlsx", "unknown"]:
    if not file_bytes_head:
        return "unknown"

    normalized_header = bytes(file_bytes_head).lstrip()
    uppercase_header = normalized_header.upper()
    if normalized_header.startswith(b"%PDF"):
        return "pdf"
    if uppercase_header.startswith(b"OFXHEADER") or uppercase_header.startswith(b"<?OFX"):
        return "ofx"
    # 中文注释：无扩展名 Excel 只在 sniffer 命中可验证 workbook 结构时进入
    # `"xlsx"` family；损坏 ZIP/OLE2 或非 Excel 包继续落到现有 UNSUPPORTED_FORMAT，
    # 不新增公开 domain/API reason code。
    if sniff(file_bytes_head) in {"xls", "xlsx"}:
        return "xlsx"
    return "unknown"


def _is_rejected_text_wrapper(*, file_name: str | None, mime_type: str | None) -> bool:
    suffix = Path(file_name or "").suffix.lower()
    normalized_mime_type = (mime_type or "").lower().split(";", maxsplit=1)[0].strip()
    return suffix in {".qif", ".tsv", ".txt"} or normalized_mime_type in {
        "application/qif",
        "application/x-qif",
        "text/qif",
        "text/plain",
        "text/tab-separated-values",
    }


def _detect_pdf_variant(
    file_text: str | Sequence[str] | None,
) -> Literal["pdf_electronic", "pdf_scanned"]:
    pages = _coerce_pdf_pages(file_text)
    if probe_pdf_text(pdf_text_per_page=pages) == "scanned":
        return "pdf_scanned"
    return "pdf_electronic"


def _coerce_pdf_pages(file_text: str | Sequence[str] | None) -> Sequence[str]:
    if file_text is None:
        return []
    if isinstance(file_text, str):
        return [file_text]
    return list(file_text)


def _join_pdf_pages(pages: Sequence[str]) -> str:
    return "\n".join(f"--- PAGE {index} ---\n{page}" for index, page in enumerate(pages, start=1))
