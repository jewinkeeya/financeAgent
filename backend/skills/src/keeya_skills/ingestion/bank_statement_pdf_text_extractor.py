from __future__ import annotations

import importlib
from dataclasses import dataclass
from io import BytesIO
from time import perf_counter
from types import ModuleType
from typing import Any

from keeya_skills.ingestion.bank_statement_pdf_text_probe import probe_pdf_text

SCANNED_PDF_DETECTED = "SCANNED_PDF_DETECTED"
PDF_TEXT_LAYER_UNAVAILABLE = "PDF_TEXT_LAYER_UNAVAILABLE"
MAX_PDF_BYTES = 50 * 1024 * 1024
# 中文注释：真实银行年度流水可能超过 20 页；这里仍保留明确页数上限，
# 但放宽到 60 页以覆盖年度 PDF 样本，并继续由字符数和耗时上限兜底。
MAX_PDF_PAGES = 60
MAX_EXTRACTED_CHARS = 200_000
# 中文注释：年度银行 PDF 的 text-layer/table extraction 在本地真实样本上可能超过
# 3 秒；银行流水任务总超时仍由上层 45 秒控制，这里只给电子 PDF 预处理留足空间。
MAX_EXTRACTION_SECONDS = 10.0


@dataclass(frozen=True, slots=True)
class BankStatementPdfTextExtraction:
    text: str | None
    reason_code: str | None
    page_count: int
    extracted_char_count: int


def fail_closed_pdf_snapshot_text(reason_code: str = SCANNED_PDF_DETECTED) -> str:
    # 中文注释：银行流水任务契约当前仍需要非空 `file_text` 才能进入 worker/checker。
    # 这里显式写入受控失败标记，而不是旧 `%PDF\n` sentinel 或伪造流水文本；
    # service 会把该标记映射为 `SCANNED_PDF_DETECTED`，不会产生 raw/normalized rows。
    return f"{reason_code}\n{PDF_TEXT_LAYER_UNAVAILABLE}"


def extract_bank_statement_pdf_text(
    pdf_bytes: bytes,
    *,
    max_bytes: int = MAX_PDF_BYTES,
    max_pages: int = MAX_PDF_PAGES,
    max_chars: int = MAX_EXTRACTED_CHARS,
    max_seconds: float = MAX_EXTRACTION_SECONDS,
) -> BankStatementPdfTextExtraction:
    # 中文注释：本 helper 只读取已持久化 PDF 字节中的 text layer/table 文本。
    # 它不做 OCR、不访问网络、不调用 LLM，也不记录全文；任何依赖缺失、损坏、
    # 超限或文本层不稳定都会返回结构化 fail-closed 结果，由上层转成 checker FAIL。
    if len(pdf_bytes) > max_bytes:
        return _failed("PDF_SIZE_LIMIT_EXCEEDED")

    pdfplumber_module, pypdf_module = _load_pdf_dependencies()
    if pdfplumber_module is None or pypdf_module is None:
        return _failed("PDF_TEXT_EXTRACTOR_UNAVAILABLE")

    started_at = perf_counter()
    try:
        page_count = _read_page_count(pdf_bytes=pdf_bytes, pypdf_module=pypdf_module)
        if page_count <= 0:
            return _failed(SCANNED_PDF_DETECTED)
        if page_count > max_pages:
            return _failed("PDF_PAGE_LIMIT_EXCEEDED", page_count=page_count)

        pages: list[str] = []
        with pdfplumber_module.open(BytesIO(pdf_bytes)) as pdf:
            for page_index, page in enumerate(pdf.pages, start=1):
                if perf_counter() - started_at > max_seconds:
                    return _failed("PDF_TEXT_EXTRACTION_TIMEOUT", page_count=page_count)
                if page_index > max_pages:
                    return _failed("PDF_PAGE_LIMIT_EXCEEDED", page_count=page_count)
                pages.append(_extract_page_text(page))
                if sum(len(page_text) for page_text in pages) > max_chars:
                    return _failed("PDF_TEXT_LIMIT_EXCEEDED", page_count=page_count)
    except Exception:  # noqa: BLE001
        # 中文注释：PDF 解析异常通常意味着损坏、加密或扫描件。这里不暴露底层异常、
        # 文件路径或 PDF 内容，避免把输入质量问题升级成未捕获运行时错误。
        return _failed(SCANNED_PDF_DETECTED)

    if probe_pdf_text(pdf_text_per_page=pages) != "electronic":
        return _failed(SCANNED_PDF_DETECTED, page_count=len(pages))

    combined_text = _join_pdf_pages(pages)
    if not _has_stable_numeric_text(combined_text):
        return _failed(SCANNED_PDF_DETECTED, page_count=len(pages))

    return BankStatementPdfTextExtraction(
        text=combined_text[:max_chars],
        reason_code=None,
        page_count=len(pages),
        extracted_char_count=min(len(combined_text), max_chars),
    )


def _load_pdf_dependencies() -> tuple[ModuleType | None, ModuleType | None]:
    try:
        return importlib.import_module("pdfplumber"), importlib.import_module("pypdf")
    except Exception:  # noqa: BLE001
        # 中文注释：依赖是 optional-import 边界，不能因本地/部署环境缺包而修改依赖文件。
        # 返回 None 交给上层 fail-closed，满足 merge-plan 对 pyproject/lock 的禁止修改。
        return None, None


def _read_page_count(*, pdf_bytes: bytes, pypdf_module: ModuleType) -> int:
    reader = pypdf_module.PdfReader(BytesIO(pdf_bytes))
    return len(reader.pages)


def _extract_page_text(page: Any) -> str:
    table_text = _extract_table_text(page)
    plain_text = page.extract_text() or ""
    # 中文注释：表格文本优先放在前面，plain text 作为补充，兼容银行 PDF
    # 有表格边界但 `extract_tables()` 为空的情况。重复内容只影响候选行去重，
    # 不改变 checker 对失败/空交易的收口。
    parts = [part for part in (table_text, plain_text.strip()) if part]
    return "\n".join(parts)


def _extract_table_text(page: Any) -> str:
    rows: list[str] = []
    for table in page.extract_tables() or []:
        for row in table or []:
            cells = [str(cell).strip() for cell in row or [] if cell is not None]
            if any(cells):
                rows.append(" ".join(cells))
    return "\n".join(rows)


def _join_pdf_pages(pages: list[str]) -> str:
    return "\n".join(
        f"--- PAGE {index} ---\n{page}" for index, page in enumerate(pages, start=1) if page.strip()
    )


def _has_stable_numeric_text(text: str) -> bool:
    # 中文注释：银行流水至少应包含日期/金额类数字信号。没有稳定数字的 PDF
    # 即使能抽出说明文字，也不能继续伪造成交易候选。
    return any(character.isdigit() for character in text) and len(text.strip()) >= 50


def _failed(
    reason_code: str,
    *,
    page_count: int = 0,
) -> BankStatementPdfTextExtraction:
    return BankStatementPdfTextExtraction(
        text=None,
        reason_code=reason_code,
        page_count=page_count,
        extracted_char_count=0,
    )
