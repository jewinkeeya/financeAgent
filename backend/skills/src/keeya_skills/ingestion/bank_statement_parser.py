from __future__ import annotations

import csv
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from io import StringIO
from itertools import chain

from keeya_skills.ingestion.bank_statement_brand_profiles import (
    detect_brand,
    resolve_column_map,
)
from keeya_skills.ingestion.bank_statement_csv_mapping import (
    CsvColumnMapping,
    date_diagnostics,
    resolve_csv_column_mapping,
)
from keeya_skills.ingestion.bank_statement_ofx_parser import parse_ofx
from keeya_skills.ingestion.bank_statement_pdf_language_profiles import (
    apply_pdf_amount_sign as _apply_pdf_amount_sign,
)
from keeya_skills.ingestion.bank_statement_pdf_language_profiles import (
    has_multilingual_debit_credit_header,
)
from keeya_skills.ingestion.bank_statement_pdf_language_profiles import (
    normalize_pdf_text as _normalize_pdf_text,
)


@dataclass(frozen=True, slots=True)
class RawRow:
    row_index: int
    raw_value: Mapping[str, object]
    parser_section: str

    def snapshot(self) -> dict[str, object]:
        return {
            "row_index": self.row_index,
            "raw_value": dict(self.raw_value),
            "parser_section": self.parser_section,
        }


@dataclass(frozen=True, slots=True)
class NormalizedRow:
    row_index: int
    normalized_value: Mapping[str, object]
    issues: tuple[str, ...]
    row_status: str
    parser_diagnostics: Mapping[str, object] = field(default_factory=dict)

    def snapshot(self) -> dict[str, object]:
        snapshot = {
            "row_index": self.row_index,
            "normalized_value": dict(self.normalized_value),
            "issues": list(self.issues),
            "row_status": self.row_status,
        }
        if self.parser_diagnostics:
            snapshot["parser_diagnostics"] = dict(self.parser_diagnostics)
        return snapshot


@dataclass(frozen=True, slots=True)
class ParseOutput:
    raw_rows: tuple[RawRow, ...]
    normalized_rows: tuple[NormalizedRow, ...]


DATE_INPUT_FORMATS = (
    "%Y-%m-%d",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d",
    "%d/%m/%Y",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d.%m.%y",
)

DATE_TOKEN_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}$"
    r"|^\d{1,2}[/-]\d{1,2}[/-]\d{4}$"
    r"|^\d{1,2}\.\d{1,2}\.\d{2,4}$"
    r"|^\d{4}/\d{2}/\d{2}$"
)
SHORT_SLASH_DATE_RE = re.compile(r"^\d{1,2}/\d{1,2}$")
PDF_DATE_PREFIX_RE = re.compile(
    r"^\s*(?P<date>\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{1,2}\.\d{1,2}\.\d{2,4}|\d{4}/\d{2}/\d{2})\b\s*(?P<rest>.*)$"
)
PDF_MONTH_DATE_PREFIX_RE = re.compile(
    r"^\s*(?P<month>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)"
    r"[a-z]*\s+(?P<day>\d{1,2})\b\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
PDF_CHECK_ENTRY_RE = re.compile(
    r"\*?\s*(?P<check>\d{3,10})\s+"
    r"(?P<date>\d{1,2}/\d{1,2})\s+"
    r"(?P<amount>[+-]?(?:\d{1,3}(?:[ ,]\d{3})*|\d+)(?:[.,]\d{1,2})?)"
)
# 中文注释：PDF 文本层中的金额 token 需要同时覆盖英美 `1,237.50`
# 与欧陆 `1.237,50` 千分位；真正的小数/千分位归一化仍由 `_parse_amount`
# 负责，避免在版式解析阶段提前猜测币种或地区。
AMOUNT_TOKEN_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:[ ,.]\d{3})*|\d+)(?:[.,]\d{1,2})?$")
PDF_FOREIGN_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
OFX_BLOCK_RE = re.compile(r"<STMTTRN>(.*?)</STMTTRN>", re.IGNORECASE | re.DOTALL)
OFX_TAG_RE = re.compile(r"<([A-Z0-9]+)>([^<\r\n]+)", re.IGNORECASE)
PDF_REFERENCE_RE = re.compile(r"^(?:FT|ET|PCCH|RFI|EZ/ZAV)[A-Z0-9/.-]+$", re.IGNORECASE)
PDF_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


@dataclass(frozen=True, slots=True)
class _PdfDateContext:
    slash_order: str
    default_year: int | None
    dot_dates_present: bool


@dataclass(frozen=True, slots=True)
class _PdfParsedTransaction:
    raw_value: Mapping[str, str]
    normalized_value: Mapping[str, object]


def parse_bank_statement_text(
    *,
    detected_format: str,
    file_text: str,
    source_file_id: str,
) -> ParseOutput:
    if detected_format == "csv":
        return _parse_delimited_text(
            file_text=file_text,
            source_file_id=source_file_id,
            parser_section="csv",
        )
    if detected_format == "xlsx":
        return _parse_delimited_text(
            file_text=file_text,
            source_file_id=source_file_id,
            parser_section="xlsx",
        )
    if detected_format == "ofx":
        return _parse_ofxparse_text(file_text=file_text, source_file_id=source_file_id)
    if detected_format == "pdf":
        return _parse_pdf_text(file_text=file_text, source_file_id=source_file_id)
    return ParseOutput(raw_rows=(), normalized_rows=())


def _parse_delimited_text(
    *,
    file_text: str,
    source_file_id: str,
    parser_section: str,
) -> ParseOutput:
    delimiter = _detect_delimiter(file_text)
    reader = csv.DictReader(StringIO(file_text), delimiter=delimiter)
    fieldnames = list(reader.fieldnames or [])
    csv_mapping = resolve_csv_column_mapping(fieldnames)
    header_map = csv_mapping.header_map
    sample_rows = _read_sample_rows(reader, limit=5)
    if not _has_required_core_mapping(header_map) or "description" not in header_map:
        # 中文注释：description 可空，但已知法国银行 profile 能补出更完整摘要时仍应使用。
        # 因此日期/金额已满足的通用 CSV 可以继续解析；命中品牌时则合并品牌列映射。
        brand_profile = detect_brand(fieldnames, sample_rows)
        if brand_profile is not None:
            header_map = {**header_map, **resolve_column_map(brand_profile, fieldnames)}

    raw_rows: list[RawRow] = []
    normalized_rows: list[NormalizedRow] = []
    for row_index, row in enumerate(chain(sample_rows, reader), start=1):
        cleaned_row = {key: _clean_cell(value) for key, value in row.items() if key is not None}
        if not any(value is not None for value in cleaned_row.values()):
            continue
        raw_rows.append(
            RawRow(
                row_index=row_index,
                raw_value=cleaned_row,
                parser_section=parser_section,
            )
        )
        if _should_skip_unbooked_revolut_row(
            row=cleaned_row,
            header_map=header_map,
            csv_mapping=csv_mapping,
        ):
            continue
        normalized_rows.append(
            _normalize_structured_row(
                row_index=row_index,
                row=cleaned_row,
                header_map=header_map,
                source_file_id=source_file_id,
                csv_mapping=csv_mapping,
            )
        )
    return ParseOutput(raw_rows=tuple(raw_rows), normalized_rows=tuple(normalized_rows))


def _parse_ofxparse_text(*, file_text: str, source_file_id: str) -> ParseOutput:
    try:
        parsed = parse_ofx(file_text)
    except Exception:
        # 中文注释：OFX 主链必须优先走 ofxparse 确定性解析；解析器无法识别的
        # 非标准/空 OFX 不回退旧 regex 猜测，以空候选交给 checker 输出
        # NO_TRANSACTIONS_FOUND 或格式失败，避免伪造交易字段。
        return ParseOutput(raw_rows=(), normalized_rows=())

    raw_rows: list[RawRow] = []
    normalized_rows: list[NormalizedRow] = []
    for row_index, transaction in enumerate(parsed["transactions"], start=1):
        normalized_value = {**transaction, "source_file_id": source_file_id}
        raw_rows.append(
            RawRow(
                row_index=row_index,
                raw_value=dict(normalized_value),
                parser_section="ofxparse",
            )
        )
        issues: list[str] = []
        if not normalized_value.get("transaction_date"):
            issues.append("missing_transaction_date")
        if normalized_value.get("amount") is None:
            issues.append("missing_amount")
        normalized_rows.append(
            NormalizedRow(
                row_index=row_index,
                normalized_value=normalized_value,
                issues=tuple(issues),
                row_status="valid" if not issues else "invalid",
            )
        )
    return ParseOutput(raw_rows=tuple(raw_rows), normalized_rows=tuple(normalized_rows))


def _should_skip_unbooked_revolut_row(
    *,
    row: Mapping[str, str | None],
    header_map: Mapping[str, str],
    csv_mapping: CsvColumnMapping,
) -> bool:
    # 中文注释：Revolut CSV 会同时给 Started Date 与 Completed Date。
    # Completed Date 才是可入账日期；State=PENDING 且 Completed Date 为空说明
    # 该交易尚未 booked，不能用 Started Date 伪造成正式交易，也不能让它拖垮
    # 同文件中已经 completed 的交易导入。
    if csv_mapping.bank_format != "revolut":
        return False
    state = (_lookup_field(row, header_map.get("state")) or "").strip().upper()
    if state != "PENDING":
        return False
    booked_date = _lookup_field(row, header_map.get("date"))
    return booked_date is None or booked_date.strip() == ""


def _parse_ofx_text(*, file_text: str, source_file_id: str) -> ParseOutput:
    currency = _extract_ofx_currency(file_text) or "EUR"
    raw_rows: list[RawRow] = []
    normalized_rows: list[NormalizedRow] = []

    for row_index, block in enumerate(OFX_BLOCK_RE.findall(file_text), start=1):
        tags = {key.upper(): value.strip() for key, value in OFX_TAG_RE.findall(block)}
        if not tags:
            continue
        raw_rows.append(
            RawRow(
                row_index=row_index,
                raw_value=tags,
                parser_section="ofx",
            )
        )

        issues: list[str] = []
        transaction_date = _parse_ofx_date(tags.get("DTPOSTED"))
        if transaction_date is None:
            issues.append("missing_transaction_date")

        amount = _parse_amount(tags.get("TRNAMT"))
        if amount is None:
            issues.append("missing_amount")

        description = _first_present(tags.get("NAME"), tags.get("MEMO"))
        normalized_value = {
            "transaction_date": transaction_date,
            "description": description,
            "amount": amount,
            "currency": currency,
            "source_file_id": source_file_id,
            "reference": tags.get("FITID"),
            "counterparty": None,
        }
        normalized_rows.append(
            NormalizedRow(
                row_index=row_index,
                normalized_value=_strip_nones(normalized_value),
                issues=tuple(issues),
                row_status="valid" if not issues else "invalid",
            )
        )
    return ParseOutput(raw_rows=tuple(raw_rows), normalized_rows=tuple(normalized_rows))


def _parse_pdf_text(*, file_text: str, source_file_id: str) -> ParseOutput:
    non_empty_lines = [line for line in (line.strip() for line in file_text.splitlines()) if line]
    if not non_empty_lines:
        return ParseOutput(raw_rows=(), normalized_rows=())

    if any(separator in non_empty_lines[0] for separator in (",", ";", "\t")):
        return _parse_delimited_text(
            file_text=file_text,
            source_file_id=source_file_id,
            parser_section="pdf_text",
        )

    pdf_rows = _parse_pdf_transaction_rows(non_empty_lines, source_file_id=source_file_id)
    if pdf_rows:
        structured_raw_rows = [
            RawRow(
                row_index=row_index,
                raw_value=row.raw_value,
                parser_section="pdf_text",
            )
            for row_index, row in enumerate(pdf_rows, start=1)
        ]
        structured_normalized_rows = [
            NormalizedRow(
                row_index=row_index,
                normalized_value=row.normalized_value,
                issues=(),
                row_status="valid",
            )
            for row_index, row in enumerate(pdf_rows, start=1)
        ]
        return ParseOutput(
            raw_rows=tuple(structured_raw_rows),
            normalized_rows=tuple(structured_normalized_rows),
        )

    raw_rows: list[RawRow] = []
    normalized_rows: list[NormalizedRow] = []
    row_index = 0
    for line in non_empty_lines:
        if line.startswith("--- PAGE"):
            continue
        parsed_line = _parse_pdf_line(line)
        if parsed_line is None:
            continue
        row_index += 1
        raw_rows.append(
            RawRow(
                row_index=row_index,
                raw_value=parsed_line,
                parser_section="pdf_text",
            )
        )
        normalized_rows.append(
            _normalize_structured_row(
                row_index=row_index,
                row=parsed_line,
                header_map={
                    "date": "date",
                    "description": "description",
                    "amount": "amount",
                    "balance": "balance",
                },
                source_file_id=source_file_id,
            )
        )
    return ParseOutput(raw_rows=tuple(raw_rows), normalized_rows=tuple(normalized_rows))


def _parse_pdf_transaction_rows(
    lines: Sequence[str],
    *,
    source_file_id: str,
) -> tuple[_PdfParsedTransaction, ...]:
    date_context = _build_pdf_date_context(lines)
    rows: list[_PdfParsedTransaction] = []
    seen_keys: set[tuple[object, ...]] = set()
    section: str | None = None
    last_transaction_date: str | None = None

    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line:
            index += 1
            continue

        section = _updated_pdf_section(line, current=section)
        if _is_pdf_noise_line(line):
            index += 1
            continue

        if section == "checks":
            for parsed_row in _parse_pdf_check_entries(
                line=line,
                date_context=date_context,
                source_file_id=source_file_id,
            ):
                _append_unique_pdf_row(rows=rows, seen_keys=seen_keys, parsed_row=parsed_row)
            index += 1
            continue

        date_prefix = _consume_pdf_date_prefix(line, date_context=date_context)
        if date_prefix is not None:
            transaction_date, rest = date_prefix
            block_lines = [rest] if rest else []
            next_index = index + 1
            while next_index < len(lines):
                next_line = lines[next_index].strip()
                if _consume_pdf_date_prefix(next_line, date_context=date_context) is not None:
                    break
                if _is_pdf_section_boundary(next_line):
                    break
                if (
                    section == "withdrawal_deposit_table"
                    and _looks_like_pdf_carried_date_row(next_line)
                ):
                    # 中文注释：CIBC 等 PDF 会把同一日期下的多笔交易拆成无日期续行。
                    # 当续行自身已经有“金额 + 余额”结构时，它是独立交易，不应并入
                    # 上一条有日期的交易块，否则会丢失手续费减免等明细。
                    break
                if _is_pdf_noise_line(next_line):
                    next_index += 1
                    continue
                block_lines.append(next_line)
                next_index += 1

            transaction_row = _parse_pdf_transaction_block(
                transaction_date=transaction_date,
                block_lines=block_lines,
                section=section,
                source_file_id=source_file_id,
            )
            if transaction_row is not None:
                last_transaction_date = transaction_date
                _append_unique_pdf_row(rows=rows, seen_keys=seen_keys, parsed_row=transaction_row)
            index = max(next_index, index + 1)
            continue

        if last_transaction_date is not None and _looks_like_pdf_carried_date_row(line):
            carried_row = _parse_pdf_transaction_block(
                transaction_date=last_transaction_date,
                block_lines=[line],
                section=section,
                source_file_id=source_file_id,
            )
            if carried_row is not None:
                _append_unique_pdf_row(rows=rows, seen_keys=seen_keys, parsed_row=carried_row)
        index += 1

    return tuple(rows)


def _build_pdf_date_context(lines: Sequence[str]) -> _PdfDateContext:
    slash_order = "day_first"
    statement_month = _extract_pdf_statement_month(lines)
    for line in lines:
        for token in re.findall(r"\b\d{1,2}/\d{1,2}/\d{4}\b", line):
            first, second, _year = [int(part) for part in token.split("/")]
            if statement_month is not None and first == statement_month:
                slash_order = "month_first"
                break
            if first <= 12 and second > 12:
                slash_order = "month_first"
                break
            if first > 12 and second <= 12:
                slash_order = "day_first"
                break
        if slash_order == "month_first":
            break

    return _PdfDateContext(
        slash_order=slash_order,
        default_year=_extract_pdf_statement_year(lines),
        dot_dates_present=any(
            re.search(r"\b\d{1,2}\.\d{1,2}\.\d{2,4}\b", line) is not None for line in lines
        ),
    )


def _extract_pdf_statement_month(lines: Sequence[str]) -> int | None:
    joined = " ".join(lines[:20])
    match = re.search(
        r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+\d{1,2},\s*\d{4}\b",
        joined,
        flags=re.IGNORECASE,
    )
    if match is None:
        return None
    return PDF_MONTHS.get(match.group(1).lower()[:3])


def _extract_pdf_statement_year(lines: Sequence[str]) -> int | None:
    joined = " ".join(lines[:60])
    period_match = re.search(
        r"\bFor\s+[A-Z][a-z]+\s+\d{1,2}\s+to\s+[A-Z][a-z]+\s+\d{1,2},\s*(\d{4})\b",
        joined,
    )
    if period_match is not None:
        return int(period_match.group(1))

    for pattern in (
        r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+\d{1,2},\s*(\d{4})\b",
        r"\b\d{1,2}[./-]\d{1,2}[./-](\d{4})\b",
    ):
        match = re.search(pattern, joined, flags=re.IGNORECASE)
        if match is not None:
            return int(match.group(1))
    return None


def _consume_pdf_date_prefix(
    line: str,
    *,
    date_context: _PdfDateContext,
) -> tuple[str, str] | None:
    date_match = PDF_DATE_PREFIX_RE.match(line)
    if date_match is not None:
        raw_date = date_match.group("date")
        if "/" in raw_date and date_context.dot_dates_present:
            return None
        transaction_date = _normalize_pdf_date_token(
            raw_date,
            date_context=date_context,
        )
        if transaction_date is not None:
            return transaction_date, date_match.group("rest").strip()

    month_match = PDF_MONTH_DATE_PREFIX_RE.match(line)
    if month_match is None or date_context.default_year is None:
        return None
    month_key = month_match.group("month").lower()[:3]
    month = PDF_MONTHS.get(month_key)
    if month is None:
        return None
    day = int(month_match.group("day"))
    return (
        f"{date_context.default_year:04d}-{month:02d}-{day:02d}",
        month_match.group("rest").strip(),
    )


def _normalize_pdf_date_token(
    value: str,
    *,
    date_context: _PdfDateContext,
) -> str | None:
    token = value.strip().rstrip(".,;")
    if "." in token:
        parts = token.split(".")
        if len(parts) == 3:
            day, month, year = parts
            if len(year) == 2:
                year = f"20{year}" if int(year) < 70 else f"19{year}"
            return _parse_date(f"{int(day):02d}.{int(month):02d}.{year}")

    if "/" in token:
        parts = token.split("/")
        if len(parts) == 2 and date_context.default_year is not None:
            first, second = [int(part) for part in parts]
            if date_context.slash_order == "month_first":
                return _parse_date(f"{date_context.default_year:04d}-{first:02d}-{second:02d}")
            return _parse_date(f"{date_context.default_year:04d}-{second:02d}-{first:02d}")
        if len(parts) == 3:
            first, second, year_number = [int(part) for part in parts]
            if date_context.slash_order == "month_first":
                return _parse_date(f"{year_number:04d}-{first:02d}-{second:02d}")
            return _parse_date(f"{year_number:04d}-{second:02d}-{first:02d}")

    return _parse_date(token)


def _updated_pdf_section(line: str, *, current: str | None) -> str | None:
    normalized = _normalize_pdf_text(line)
    folded = line.casefold()
    if "checks listed" in normalized:
        return "checks"
    if "deposits other credits" in normalized:
        return "credit"
    if "other debits" in normalized:
        return "debit"
    if "transaction details" in normalized:
        return "transaction_details"
    if "withdrawals" in normalized and "deposits" in normalized and "balance" in normalized:
        return "withdrawal_deposit_table"
    if "date item credit debit balance" in normalized:
        return "credit_debit_table"
    if ("debet" in normalized and "kredit" in normalized) or (
        "дебет" in folded and "кредит" in folded
    ):
        return "debit_credit_table"
    if has_multilingual_debit_credit_header(normalized=normalized, folded=folded):
        return "debit_credit_table"
    return current


def _is_pdf_section_boundary(line: str) -> bool:
    folded = line.casefold()
    normalized = _normalize_pdf_text(line)
    if _updated_pdf_section(line, current=None) is not None or line.startswith("--- PAGE"):
        return True
    if any(
        marker in folded
        for marker in (
            "номер счета",
            "тип счета",
            "валюта",
            "остаток",
            "оборот",
            "персональный код",
        )
    ):
        return True
    return normalized.startswith(
        (
            "account number",
            "account holder",
            "balance carried forward",
            "total for",
            "this period",
            "total overdraft fees",
            "total returned item fees",
            "page ",
        )
    )


def _is_pdf_noise_line(line: str) -> bool:
    normalized = _normalize_pdf_text(line)
    if not normalized:
        return True
    if line.startswith("--- PAGE"):
        return True
    if set(line) <= {"-", "*", " "}:
        return True
    return normalized in {
        "date description withdrawals deposits balance",
        "date item credit debit balance",
        "date",
        "vid",
        "detali sdelki nomer platezha bank nomer tranz debet kredit",
    }


def _parse_pdf_check_entries(
    *,
    line: str,
    date_context: _PdfDateContext,
    source_file_id: str,
) -> tuple[_PdfParsedTransaction, ...]:
    rows: list[_PdfParsedTransaction] = []
    for match in PDF_CHECK_ENTRY_RE.finditer(line):
        transaction_date = _normalize_pdf_date_token(
            match.group("date"),
            date_context=date_context,
        )
        amount = _parse_amount(match.group("amount"))
        if transaction_date is None or amount is None:
            continue
        check_number = match.group("check")
        amount = -abs(amount)
        raw_value = {
            "date": transaction_date,
            "description": f"Check {check_number}",
            "amount": f"{amount:.2f}",
            "reference": check_number,
        }
        rows.append(
            _PdfParsedTransaction(
                raw_value=raw_value,
                normalized_value={
                    "transaction_date": transaction_date,
                    "description": raw_value["description"],
                    "amount": amount,
                    "currency": "EUR",
                    "source_file_id": source_file_id,
                    "reference": check_number,
                },
            )
        )
    return tuple(rows)


def _parse_pdf_transaction_block(
    *,
    transaction_date: str,
    block_lines: Sequence[str],
    section: str | None,
    source_file_id: str,
) -> _PdfParsedTransaction | None:
    block_text = " ".join(line.strip() for line in block_lines if line.strip())
    if not block_text:
        return None
    tokens = block_text.split()
    foreign_card_row = _parse_pdf_foreign_card_block(
        transaction_date=transaction_date,
        tokens=tokens,
        source_file_id=source_file_id,
    )
    if foreign_card_row is not None:
        return foreign_card_row

    amount_info = _extract_pdf_amount_info(tokens)
    if amount_info is None:
        return None
    amount_token, balance_token, amount_index, balance_index = amount_info
    amount = _parse_amount(amount_token)
    if amount is None:
        return None

    reference = _extract_pdf_reference(tokens)
    description = _build_pdf_description(
        tokens=tokens,
        ignored_indices={amount_index, *(set() if balance_index is None else {balance_index})},
    )
    if reference is not None:
        description = _remove_pdf_reference_tokens(description)
    description = _clean_pdf_description(description)
    if not description or _is_pdf_balance_or_summary_description(description):
        return None
    if _is_cyrillic_credit_fee_description(description) and amount_token == balance_token:
        # 中文注释：Citadele 俄语 PDF 的罚息行会把同一金额打印两次，
        # 第二个值不是 running balance。若保留 balance，会让 checker 把相邻
        # 罚息月份误判为余额不连续；这里只移除伪 balance，不改变交易金额。
        balance_token = None

    amount = _apply_pdf_amount_sign(
        amount=amount,
        raw_amount_token=amount_token,
        description=description,
        section=section,
    )
    raw_value = {
        "date": transaction_date,
        "description": description,
        "amount": f"{amount:.2f}",
    }
    normalized_value: dict[str, object] = {
        "transaction_date": transaction_date,
        "description": description,
        "amount": amount,
        "currency": "EUR",
        "source_file_id": source_file_id,
    }
    balance = _parse_amount(balance_token) if balance_token is not None else None
    if balance is not None:
        raw_value["balance"] = balance_token or ""
        normalized_value["balance"] = balance
    if reference is not None:
        raw_value["reference"] = reference
        normalized_value["reference"] = reference
    return _PdfParsedTransaction(raw_value=raw_value, normalized_value=normalized_value)


def _parse_pdf_foreign_card_block(
    *,
    transaction_date: str,
    tokens: Sequence[str],
    source_file_id: str,
) -> _PdfParsedTransaction | None:
    amount_label_index = _find_pdf_foreign_amount_label_index(tokens)
    rate_index = _find_pdf_rate_label_index(tokens)
    if amount_label_index is None or rate_index is None:
        return None

    original = _extract_pdf_original_currency_amount(tokens, amount_label_index=amount_label_index)
    reference = _extract_pdf_reference(tokens)
    settlement_amount = _extract_pdf_foreign_settlement_amount(
        tokens=tokens,
        reference=reference,
        amount_label_index=amount_label_index,
    )
    if original is None or reference is None or settlement_amount is None:
        return None

    rate = tokens[rate_index + 1].strip(",;") if rate_index + 1 < len(tokens) else None
    description = f"Сумма: {original[0]} Курс {rate}".strip() if rate else f"Сумма: {original[0]}"
    amount = -abs(settlement_amount)
    raw_value = {
        "date": transaction_date,
        "description": description,
        "amount": f"{amount:.2f}",
        "reference": reference,
        "original_currency_amount": f"{original[0]} {original[1]}",
    }
    normalized_value = {
        "transaction_date": transaction_date,
        "description": description,
        "amount": amount,
        "currency": "EUR",
        "source_file_id": source_file_id,
        "reference": reference,
        "original_currency_amount": raw_value["original_currency_amount"],
    }
    return _PdfParsedTransaction(raw_value=raw_value, normalized_value=normalized_value)


def _find_pdf_foreign_amount_label_index(tokens: Sequence[str]) -> int | None:
    for index, token in enumerate(tokens):
        if token.strip().casefold().startswith("сумма"):
            return index
    return None


def _find_pdf_rate_label_index(tokens: Sequence[str]) -> int | None:
    for index, token in enumerate(tokens):
        if token.strip().casefold().startswith("курс"):
            return index
    return None


def _extract_pdf_original_currency_amount(
    tokens: Sequence[str],
    *,
    amount_label_index: int,
) -> tuple[str, str] | None:
    for index in range(amount_label_index + 1, min(len(tokens), amount_label_index + 5)):
        currency = tokens[index].strip().strip(":,;").upper()
        if not PDF_FOREIGN_CURRENCY_RE.match(currency) or currency == "EUR":
            continue
        if index + 1 >= len(tokens):
            return None
        amount_token = _clean_pdf_amount_token(tokens[index + 1])
        if amount_token is None or not AMOUNT_TOKEN_RE.match(amount_token):
            return None
        return currency, amount_token
    return None


def _extract_pdf_foreign_settlement_amount(
    *,
    tokens: Sequence[str],
    reference: str | None,
    amount_label_index: int,
) -> float | None:
    if reference is None:
        return None
    reference_index = _find_pdf_reference_index(tokens, reference=reference)
    if reference_index is None:
        return None
    for index in range(reference_index + 1, min(len(tokens), reference_index + 4)):
        amount = _parse_amount(_clean_pdf_amount_token(tokens[index]))
        if amount is not None:
            return amount
    for index in range(reference_index - 1, max(-1, amount_label_index - 4), -1):
        amount = _parse_amount(_clean_pdf_amount_token(tokens[index]))
        if amount is not None:
            return amount
    return None


def _find_pdf_reference_index(tokens: Sequence[str], *, reference: str) -> int | None:
    for index, token in enumerate(tokens):
        if token.strip().strip(",;") == reference:
            return index
    return None


def _extract_pdf_amount_info(
    tokens: Sequence[str],
) -> tuple[str, str | None, int, int | None] | None:
    amount_candidates: list[tuple[int, str]] = []
    for index, token in enumerate(tokens):
        cleaned = _clean_pdf_amount_token(token)
        if cleaned is not None and AMOUNT_TOKEN_RE.match(cleaned):
            amount_candidates.append((index, cleaned))
    if not amount_candidates:
        return None

    strong_candidates = [
        (index, token)
        for index, token in amount_candidates
        if _is_strong_amount_candidate(token)
    ]
    if not strong_candidates:
        return None

    if len(strong_candidates) >= 2:
        amount_index, amount_token = strong_candidates[-2]
        balance_index, balance_token = strong_candidates[-1]
        if _is_strong_amount_candidate(amount_token) and _is_strong_amount_candidate(balance_token):
            return amount_token, balance_token, amount_index, balance_index

    amount_index, amount_token = strong_candidates[-1]
    return amount_token, None, amount_index, None


def _clean_pdf_amount_token(token: str) -> str | None:
    cleaned = token.strip().strip("|")
    cleaned = cleaned.replace("$", "").replace("£", "").replace("€", "")
    cleaned = cleaned.replace("\u2010", "-").replace("\u2011", "-").replace("\u2013", "-")
    cleaned = cleaned.strip()
    return cleaned or None


def _extract_pdf_reference(tokens: Sequence[str]) -> str | None:
    for token in reversed(tokens):
        candidate = token.strip().strip(",;")
        if PDF_REFERENCE_RE.match(candidate):
            if candidate.upper().startswith("RFI"):
                continue
            return candidate
    for token in reversed(tokens):
        candidate = token.strip().strip(",;")
        if PDF_REFERENCE_RE.match(candidate):
            return candidate
    return None


def _build_pdf_description(tokens: Sequence[str], *, ignored_indices: set[int]) -> str:
    description_tokens: list[str] = []
    for index, token in enumerate(tokens):
        if index in ignored_indices:
            continue
        cleaned = token.strip()
        if _clean_pdf_amount_token(cleaned) is not None and AMOUNT_TOKEN_RE.match(
            _clean_pdf_amount_token(cleaned) or ""
        ):
            continue
        description_tokens.append(cleaned)
    return " ".join(description_tokens)


def _remove_pdf_reference_tokens(description: str) -> str:
    tokens = [
        token
        for token in description.split()
        if not PDF_REFERENCE_RE.match(token.strip().strip(",;"))
    ]
    return " ".join(tokens)


def _clean_pdf_description(description: str) -> str:
    cleaned = re.sub(r"\s+", " ", description).strip(" ,;")
    return cleaned


def _is_pdf_balance_or_summary_description(description: str) -> bool:
    normalized = _normalize_pdf_text(description)
    folded = description.casefold()
    if "fee waiver" in normalized:
        return False
    if _is_cyrillic_credit_fee_echo_description(folded):
        return True
    if normalized.startswith(("opening balance", "beginning balance", "closing balance")):
        return True
    if normalized.startswith(("balance carried forward", "total for", "total returned")):
        return True
    return normalized in {"balance", "per statement", "this period year to date"}


def _is_cyrillic_credit_fee_echo_description(folded_description: str) -> bool:
    return (
        "штрафные санкции" in folded_description
        and "плата за пользование" not in folded_description
    )


def _is_cyrillic_credit_fee_description(description: str) -> bool:
    folded = description.casefold()
    return "плата за пользование" in folded and "штрафные санкции" in folded


def _looks_like_pdf_carried_date_row(line: str) -> bool:
    normalized = _normalize_pdf_text(line)
    if _is_pdf_balance_or_summary_description(line):
        return False
    if not normalized or normalized.startswith(("page ", "contact ", "outside ")):
        return False
    amount_count = sum(
        1
        for token in line.split()
        for cleaned in [_clean_pdf_amount_token(token)]
        if cleaned is not None and AMOUNT_TOKEN_RE.match(cleaned)
    )
    return amount_count >= 2


def _append_unique_pdf_row(
    *,
    rows: list[_PdfParsedTransaction],
    seen_keys: set[tuple[object, ...]],
    parsed_row: _PdfParsedTransaction,
) -> None:
    normalized = parsed_row.normalized_value
    transaction_date = normalized.get("transaction_date")
    amount = _pdf_row_amount_for_key(normalized)
    if amount is None:
        return
    reference = normalized.get("reference")
    if reference is not None:
        key = (transaction_date, abs(round(amount, 2)), reference)
    else:
        key = (
            transaction_date,
            round(amount, 2),
            _normalize_pdf_text(str(normalized.get("description") or ""))[:80],
        )
    if key in seen_keys:
        return
    seen_keys.add(key)
    rows.append(parsed_row)


def _pdf_row_amount_for_key(normalized: Mapping[str, object]) -> float | None:
    value = normalized.get("amount")
    if isinstance(value, int | float):
        return float(value)
    return None


def _parse_pdf_line(line: str) -> dict[str, str] | None:
    tokens = line.strip().split()
    if len(tokens) < 3 or not DATE_TOKEN_RE.match(tokens[0]):
        return None
    trailing_tokens = tokens[1:]
    if trailing_tokens and _is_currency_token(trailing_tokens[-1]):
        trailing_tokens = trailing_tokens[:-1]
    if not trailing_tokens:
        return None

    balance: str | None = None
    if (
        len(trailing_tokens) >= 2
        and AMOUNT_TOKEN_RE.match(trailing_tokens[-1])
        and AMOUNT_TOKEN_RE.match(trailing_tokens[-2])
        and _is_strong_amount_candidate(trailing_tokens[-1])
        and _is_strong_amount_candidate(trailing_tokens[-2])
    ):
        balance = trailing_tokens.pop()
        amount = trailing_tokens.pop()
    elif AMOUNT_TOKEN_RE.match(trailing_tokens[-1]):
        amount = trailing_tokens.pop()
    else:
        return None

    if not trailing_tokens:
        return None

    parsed_line = {
        "date": tokens[0],
        "description": " ".join(trailing_tokens),
        "amount": amount,
    }
    if balance is not None:
        parsed_line["balance"] = balance
    return parsed_line


def _normalize_structured_row(
    *,
    row_index: int,
    row: Mapping[str, str | None],
    header_map: Mapping[str, str],
    source_file_id: str,
    csv_mapping: CsvColumnMapping | None = None,
) -> NormalizedRow:
    issues: list[str] = []

    raw_date_value = _lookup_field(row, header_map.get("date"))
    transaction_date = _parse_date(raw_date_value)
    if transaction_date is None:
        issues.append("missing_transaction_date")

    amount = _extract_amount(row=row, header_map=header_map)
    if amount is None:
        issues.append("missing_amount")

    description = _lookup_field(row, header_map.get("description"))
    # 中文注释：PRD08 confirmed transaction record 的 description 可空。
    # 解析行有效性只由日期和金额决定；有摘要时保留，缺失时不制造空字符串。
    currency = _lookup_field(row, header_map.get("currency")) or "EUR"
    normalized_value: dict[str, object] = {
        "transaction_date": transaction_date,
        "description": description,
        "amount": amount,
        "currency": currency,
        "source_file_id": source_file_id,
    }
    balance = _parse_amount(_lookup_field(row, header_map.get("balance")))
    if balance is not None:
        normalized_value["balance"] = balance
    reference = _lookup_field(row, header_map.get("reference"))
    if reference is not None:
        normalized_value["reference"] = reference
    counterparty = _lookup_field(row, header_map.get("counterparty"))
    if counterparty is not None:
        normalized_value["counterparty"] = counterparty

    parser_diagnostics = (
        date_diagnostics(
            csv_mapping,
            raw_date_value=raw_date_value,
            parsed_date=transaction_date,
        )
        if csv_mapping is not None
        else {}
    )
    return NormalizedRow(
        row_index=row_index,
        normalized_value=_strip_nones(normalized_value),
        issues=tuple(issues),
        row_status="valid" if not issues else "invalid",
        parser_diagnostics=parser_diagnostics,
    )


def _extract_amount(
    *,
    row: Mapping[str, str | None],
    header_map: Mapping[str, str],
) -> float | None:
    amount_value = _lookup_field(row, header_map.get("amount"))
    amount = _parse_amount(amount_value)
    if amount is not None:
        return amount

    debit = _parse_amount(_lookup_field(row, header_map.get("debit")))
    credit = _parse_amount(_lookup_field(row, header_map.get("credit")))
    if debit is None and credit is None:
        return None
    if credit is not None and credit != 0:
        return abs(credit)
    if debit is not None:
        return -abs(debit)
    return 0.0


def _has_required_core_mapping(header_map: Mapping[str, str]) -> bool:
    has_amount = "amount" in header_map or ("debit" in header_map and "credit" in header_map)
    # 中文注释：description 不再是交易确认硬核心；CSV/OFX 只要能定位日期与金额，
    # 就可以进入 normalized row，后续 description 为空时由持久化层写 NULL。
    return "date" in header_map and has_amount


def _lookup_field(row: Mapping[str, str | None], field_name: str | None) -> str | None:
    if field_name is None:
        return None
    return row.get(field_name)


def _read_sample_rows(
    reader: csv.DictReader[str],
    *,
    limit: int,
) -> list[dict[str, str | None]]:
    # brand profile 只需要前几行判断 banner/品牌列；读取后再用 chain 放回主循环。
    # 这样保留现有逐行归一化行为，同时避免为了检测 profile 重新解析整份 CSV。
    sample_rows: list[dict[str, str | None]] = []
    for _index in range(limit):
        try:
            sample_rows.append(next(reader))
        except StopIteration:
            break
    return sample_rows


def _detect_delimiter(file_text: str) -> str:
    first_non_empty_line = next((line for line in file_text.splitlines() if line.strip()), "")
    delimiter_counts = {
        ",": first_non_empty_line.count(","),
        ";": first_non_empty_line.count(";"),
        "\t": first_non_empty_line.count("\t"),
    }
    return max(delimiter_counts, key=lambda delimiter: delimiter_counts[delimiter])


def _parse_date(value: str | None) -> str | None:
    if value is None:
        return None
    for date_format in DATE_INPUT_FORMATS:
        try:
            return datetime.strptime(value, date_format).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _parse_ofx_date(value: str | None) -> str | None:
    if value is None:
        return None
    digits = "".join(character for character in value if character.isdigit())
    if len(digits) < 8:
        return None
    return _parse_date(f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}")


def _parse_amount(value: str | None) -> float | None:
    if value is None:
        return None
    compact = value.replace("\u00a0", " ").replace(" ", "")
    compact = compact.replace("\u2010", "-").replace("\u2011", "-").replace("\u2013", "-")
    compact = (
        compact.replace("EUR", "")
        .replace("USD", "")
        .replace("GBP", "")
        .replace("CHF", "")
        .replace("€", "")
        .replace("$", "")
        .replace("£", "")
    )
    if not compact:
        return None

    if "," in compact and "." in compact:
        if compact.rfind(",") > compact.rfind("."):
            compact = compact.replace(".", "").replace(",", ".")
        else:
            compact = compact.replace(",", "")
    elif compact.count(",") == 1 and compact.count(".") == 0:
        integer_part, fractional_part = compact.split(",", maxsplit=1)
        if len(fractional_part) == 3 and integer_part.lstrip("+-").isdigit():
            compact = compact.replace(",", "")
        else:
            compact = compact.replace(",", ".")
    else:
        compact = compact.replace(",", "")

    try:
        return float(compact)
    except ValueError:
        return None


def _extract_ofx_currency(file_text: str) -> str | None:
    match = re.search(r"<CURDEF>([A-Z]{3})", file_text, re.IGNORECASE)
    if match is None:
        return None
    return match.group(1).upper()


def _normalize_header(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    lowered = ascii_text.lower().strip()
    lowered = lowered.replace("'", " ")
    lowered = re.sub(r"[^a-z0-9]+", " ", lowered)
    return re.sub(r"\s+", " ", lowered).strip()


def _clean_cell(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _strip_nones(value: Mapping[str, object]) -> dict[str, object]:
    return {key: field for key, field in value.items() if field is not None}


def _first_present(*values: str | None) -> str | None:
    return next((value for value in values if value is not None and value != ""), None)


def _is_currency_token(value: str) -> bool:
    return value in {"EUR", "USD", "GBP", "CHF", "€"}


def _is_strong_amount_candidate(value: str) -> bool:
    return value.startswith(("+", "-")) or "." in value or "," in value
