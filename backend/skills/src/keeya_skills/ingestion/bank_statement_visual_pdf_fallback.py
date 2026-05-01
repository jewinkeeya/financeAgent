from __future__ import annotations

import csv
import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from keeya_skills.ingestion.bank_statement_ocr_provider import (
    extract_bank_statement_ocr_with_gemini,
    fake_bank_statement_ocr_result,
    is_fake_or_disabled_provider,
    resolve_bank_statement_ocr_provider_config,
)
from keeya_skills.ingestion.ocr_provider import OcrProviderError

SCANNED_PDF_VISUAL_FALLBACK = "SCANNED_PDF_VISUAL_FALLBACK"
SCANNED_PDF_VISUAL_EMPTY = "SCANNED_PDF_VISUAL_EMPTY"
SCANNED_PDF_NO_TABLE = "SCANNED_PDF_NO_TABLE"

BANK_STATEMENT_VISUAL_PDF_PROMPT_REF = (
    "inline:keeya_skills.ingestion.bank_statement_visual_pdf_fallback:v1"
)
BANK_STATEMENT_VISUAL_PDF_PROMPT_VERSION = "v1"
BANK_STATEMENT_VISUAL_PDF_PROMPT = """\
You are extracting visible transaction table rows from a scanned bank statement PDF.
Return only bank statement transaction rows, preserving row order.
Do not infer missing values and do not create accounting-confirmed values.
For each visible transaction row, capture date, description, amount or debit/credit,
currency, reference, counterparty, and balance when visible.
This output is only raw extraction text for bank_statement_parse and must be checked later.
"""

_CSV_HEADERS = (
    "Date",
    "Description",
    "Amount",
    "Currency",
    "Reference",
    "Counterparty",
    "Balance",
)
_TEXT_ROW_RE = re.compile(
    r"^(?P<date>\d{4}[-/]\d{2}[-/]\d{2})\s+"
    r"(?P<description>.+?)\s+"
    r"(?P<amount>[+-]?(?:\d{1,3}(?:[ ,]\d{3})*|\d+)(?:[.,]\d{1,2})?)"
    r"(?:\s+(?P<currency>[A-Z]{3}))?\s*$"
)


@dataclass(frozen=True, slots=True)
class BankStatementVisualProviderResult:
    provider: str
    model: str
    rows: Sequence[Mapping[str, object]] = ()
    text: str | None = None
    pages_processed: int = 0
    error_code: str | None = None
    trace: Mapping[str, object] | None = None


@dataclass(frozen=True, slots=True)
class BankStatementVisualPdfFallbackResult:
    csv_like_text: str | None
    reason_code: str | None
    provider: str | None
    model: str | None
    pages_processed: int
    provider_trace: Mapping[str, object]
    prompt_ref: str = BANK_STATEMENT_VISUAL_PDF_PROMPT_REF
    prompt_version: str = BANK_STATEMENT_VISUAL_PDF_PROMPT_VERSION
    row_count: int = 0

    def snapshot(self) -> dict[str, object]:
        # 中文注释：payload 只输出诊断元数据和 CSV-like 文本长度，不回传整段
        # OCR 明细；真正的明细仍通过 parser 的 raw_rows/normalized_rows 暴露，
        # 避免 provider trace 成为另一份可被误用的业务事实来源。
        return {
            "reason_code": self.reason_code,
            "error_code": self.reason_code,
            "provider": self.provider,
            "model": self.model,
            "pages_processed": self.pages_processed,
            "prompt_ref": self.prompt_ref,
            "prompt_version": self.prompt_version,
            "row_count": self.row_count,
            "csv_like_text_length": len(self.csv_like_text or ""),
            "trace": dict(self.provider_trace),
        }


class BankStatementVisualPdfProvider(Protocol):
    def extract_bank_statement_pdf(
        self,
        *,
        pdf_bytes: bytes,
        source_file_id: str,
        file_name: str | None,
        prompt: str,
        prompt_ref: str,
    ) -> BankStatementVisualProviderResult: ...


class DefaultBankStatementVisualPdfProvider:
    def extract_bank_statement_pdf(
        self,
        *,
        pdf_bytes: bytes,
        source_file_id: str,
        file_name: str | None,
        prompt: str,
        prompt_ref: str,
    ) -> BankStatementVisualProviderResult:
        # 中文注释：默认 provider 复用银行流水专属 OCR provider 能力，只把输出
        # 作为 visual fallback 的 raw extraction 来源；这里不调用 invoice service
        # 主流程，也不写 confirmed_value / PRD09 下游。prompt_ref 写入 trace，便于
        # 审计该次扫描 PDF 走的是银行流水视觉兜底语义。
        _ = prompt
        try:
            config = resolve_bank_statement_ocr_provider_config()
        except OcrProviderError as exc:
            return BankStatementVisualProviderResult(
                provider=exc.provider,
                model="unknown",
                error_code=exc.error_code,
                trace={
                    "provider": exc.provider,
                    "source_file_id": source_file_id,
                    "file_name": file_name,
                    "prompt_ref": prompt_ref,
                    "error_code": exc.error_code,
                },
            )

        if config is None or is_fake_or_disabled_provider(config):
            provider_result = fake_bank_statement_ocr_result(
                config=config,
                pdf_bytes=pdf_bytes,
                source_file_id=source_file_id,
                file_name=file_name,
            )
        else:
            provider_result = extract_bank_statement_ocr_with_gemini(
                pdf_bytes=pdf_bytes,
                source_file_id=source_file_id,
                file_name=file_name,
                config=config,
            )

        return BankStatementVisualProviderResult(
            provider=provider_result.provider,
            model=provider_result.model,
            text=provider_result.extracted_text,
            pages_processed=provider_result.pages_processed,
            error_code=provider_result.error_code,
            trace={**dict(provider_result.trace), "prompt_ref": prompt_ref},
        )


def run_bank_statement_visual_pdf_fallback(
    *,
    pdf_bytes: bytes | None,
    source_file_id: str,
    file_name: str | None,
    provider: BankStatementVisualPdfProvider | None = None,
) -> BankStatementVisualPdfFallbackResult:
    if not pdf_bytes:
        # 中文注释：service 只有拿到原始 PDF bytes 才能做视觉 OCR；缺 bytes 时
        # 不能把 `%PDF` sentinel 或聊天文本伪装成文件内容，只能 fail closed。
        return _failure_result(
            reason_code=SCANNED_PDF_VISUAL_FALLBACK,
            provider=None,
            model=None,
            pages_processed=0,
            trace={
                "source_file_id": source_file_id,
                "file_name": file_name,
                "prompt_ref": BANK_STATEMENT_VISUAL_PDF_PROMPT_REF,
                "error_code": "scanned_pdf_bytes_missing",
            },
        )

    visual_provider = provider or DefaultBankStatementVisualPdfProvider()
    try:
        provider_result = visual_provider.extract_bank_statement_pdf(
            pdf_bytes=pdf_bytes,
            source_file_id=source_file_id,
            file_name=file_name,
            prompt=BANK_STATEMENT_VISUAL_PDF_PROMPT,
            prompt_ref=BANK_STATEMENT_VISUAL_PDF_PROMPT_REF,
        )
    except Exception as exc:  # noqa: BLE001
        # 中文注释：provider 网络、超时、SDK 或配置异常都不能穿透到 worker。
        # 统一映射为视觉 fallback 失败，由 checker 以结构化 reason 收口。
        return _failure_result(
            reason_code=SCANNED_PDF_VISUAL_FALLBACK,
            provider=None,
            model=None,
            pages_processed=0,
            trace={
                "source_file_id": source_file_id,
                "file_name": file_name,
                "prompt_ref": BANK_STATEMENT_VISUAL_PDF_PROMPT_REF,
                "error_type": type(exc).__name__,
            },
        )

    provider_trace = {
        **dict(provider_result.trace or {}),
        "provider": provider_result.provider,
        "model": provider_result.model,
        "prompt_ref": BANK_STATEMENT_VISUAL_PDF_PROMPT_REF,
    }
    if (
        provider_result.error_code is not None
        and provider_result.error_code != "empty_extracted_text"
    ):
        return _failure_result(
            reason_code=SCANNED_PDF_VISUAL_FALLBACK,
            provider=provider_result.provider,
            model=provider_result.model,
            pages_processed=provider_result.pages_processed,
            trace={**provider_trace, "error_code": provider_result.error_code},
        )

    visible_text = (provider_result.text or "").strip()
    provider_rows = tuple(_csv_row_from_provider_row(row) for row in provider_result.rows)
    text_rows = tuple(_csv_rows_from_text(visible_text)) if not provider_rows else ()
    rows = tuple(row for row in (*provider_rows, *text_rows) if row is not None)
    if not rows and not visible_text:
        return _failure_result(
            reason_code=SCANNED_PDF_VISUAL_EMPTY,
            provider=provider_result.provider,
            model=provider_result.model,
            pages_processed=provider_result.pages_processed,
            trace=provider_trace,
        )
    if not rows:
        return _failure_result(
            reason_code=SCANNED_PDF_NO_TABLE,
            provider=provider_result.provider,
            model=provider_result.model,
            pages_processed=provider_result.pages_processed,
            trace=provider_trace,
        )

    csv_like_text = _rows_to_csv_like_text(rows)
    return BankStatementVisualPdfFallbackResult(
        csv_like_text=csv_like_text,
        reason_code=None,
        provider=provider_result.provider,
        model=provider_result.model,
        pages_processed=provider_result.pages_processed,
        provider_trace=provider_trace,
        row_count=len(rows),
    )


def _failure_result(
    *,
    reason_code: str,
    provider: str | None,
    model: str | None,
    pages_processed: int,
    trace: Mapping[str, object],
) -> BankStatementVisualPdfFallbackResult:
    return BankStatementVisualPdfFallbackResult(
        csv_like_text=None,
        reason_code=reason_code,
        provider=provider,
        model=model,
        pages_processed=pages_processed,
        provider_trace=dict(trace),
    )


def _csv_row_from_provider_row(row: Mapping[str, object]) -> dict[str, str] | None:
    # 中文注释：视觉 provider 可能返回不同语言/命名的表格字段；这里仅归一化
    # 银行流水 parser 已支持的最小列，不补推缺失日期或金额，避免 OCR 阶段造事实。
    date = _first_text(row, "date", "transaction_date", "booking_date", "posting_date")
    description = _first_text(
        row,
        "description",
        "narrative",
        "details",
        "detail",
        "label",
        "libelle",
        "merchant",
    )
    amount = _amount_text(row)
    if date is None or amount is None:
        return None
    return {
        "Date": date,
        "Description": description or "",
        "Amount": amount,
        "Currency": _first_text(row, "currency", "devise") or "",
        "Reference": _first_text(row, "reference", "ref", "transaction_id") or "",
        "Counterparty": _first_text(row, "counterparty", "beneficiary", "payer") or "",
        "Balance": _first_text(row, "balance", "running_balance", "solde") or "",
    }


def _csv_rows_from_text(text: str) -> tuple[dict[str, str], ...]:
    if not text:
        return ()
    csv_rows = _csv_rows_from_possible_csv_text(text)
    if csv_rows:
        return csv_rows

    rows: list[dict[str, str]] = []
    for line in text.splitlines():
        match = _TEXT_ROW_RE.match(line.strip())
        if match is None:
            continue
        rows.append(
            {
                "Date": match.group("date").replace("/", "-"),
                "Description": match.group("description").strip(),
                "Amount": match.group("amount"),
                "Currency": match.group("currency") or "",
                "Reference": "",
                "Counterparty": "",
                "Balance": "",
            }
        )
    return tuple(rows)


def _csv_rows_from_possible_csv_text(text: str) -> tuple[dict[str, str], ...]:
    try:
        reader = csv.DictReader(io.StringIO(text))
        if reader.fieldnames is None:
            return ()
        rows = [
            parsed
            for row in reader
            for parsed in [_csv_row_from_provider_row(row)]
            if parsed is not None
        ]
    except csv.Error:
        return ()
    return tuple(rows)


def _rows_to_csv_like_text(rows: Sequence[Mapping[str, str]]) -> str:
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=list(_CSV_HEADERS), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({header: row.get(header, "") for header in _CSV_HEADERS})
    return output.getvalue().strip()


def _amount_text(row: Mapping[str, object]) -> str | None:
    amount = _first_text(row, "amount", "montant")
    if amount is not None:
        return amount
    debit = _first_text(row, "debit", "debit_amount")
    if debit is not None:
        stripped = debit.lstrip()
        return stripped if stripped.startswith("-") else f"-{stripped}"
    return _first_text(row, "credit", "credit_amount")


def _first_text(row: Mapping[str, object], *keys: str) -> str | None:
    lowered = {str(key).casefold(): value for key, value in row.items()}
    for key in keys:
        value = lowered.get(key.casefold())
        if value is None or isinstance(value, bool):
            continue
        text = str(value).strip()
        if text:
            return text
    return None
