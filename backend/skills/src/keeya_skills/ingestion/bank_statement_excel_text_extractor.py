from __future__ import annotations

import csv
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from io import BytesIO, StringIO

from python_calamine import CalamineError, load_workbook

from keeya_skills.ingestion.bank_statement_csv_mapping import resolve_csv_column_mapping

EXCEL_NO_SHEET = "EXCEL_NO_SHEET"
EXCEL_EMPTY_SHEET = "EXCEL_EMPTY_SHEET"
EXCEL_MULTI_SHEET_AMBIGUOUS = "EXCEL_MULTI_SHEET_AMBIGUOUS"
EXCEL_PARSE_FAIL = "EXCEL_PARSE_FAIL"


@dataclass(frozen=True, slots=True)
class BankStatementExcelExtraction:
    file_text: str
    trace: dict[str, object]
    reason_code: str | None = None


@dataclass(frozen=True, slots=True)
class _SheetCandidate:
    sheet_name: str
    header_row_index: int | None
    rows: tuple[tuple[str | None, ...], ...]
    score: int
    transaction_row_count: int


def extract_bank_statement_excel_text(
    file_bytes: bytes | None,
    *,
    source_filename: str | None,
    mime_type: str | None,
) -> BankStatementExcelExtraction:
    """读取银行流水 Excel，并输出供 CSV parser 复用的受控表格文本。"""

    excel_format = _excel_format(source_filename=source_filename, mime_type=mime_type)
    parser_version = _parser_version()
    if not file_bytes:
        return _failure_extraction(
            candidate_sheet_names=(),
            excel_format=excel_format,
            parser_version=parser_version,
            reason_code=EXCEL_PARSE_FAIL,
            selected_sheet_name=None,
        )

    try:
        workbook = load_workbook(BytesIO(file_bytes))
        sheet_names = tuple(workbook.sheet_names)
    except (CalamineError, OSError, ValueError) as exc:
        return _failure_extraction(
            candidate_sheet_names=(),
            diagnostic=type(exc).__name__,
            excel_format=excel_format,
            parser_version=parser_version,
            reason_code=EXCEL_PARSE_FAIL,
            selected_sheet_name=None,
        )

    if not sheet_names:
        return _failure_extraction(
            candidate_sheet_names=(),
            excel_format=excel_format,
            parser_version=parser_version,
            reason_code=EXCEL_NO_SHEET,
            selected_sheet_name=None,
        )

    candidates: list[_SheetCandidate] = []
    for sheet_name in sheet_names:
        try:
            sheet_rows = workbook.get_sheet_by_name(sheet_name).to_python()
        except (CalamineError, ValueError):
            continue
        candidates.append(_sheet_candidate(sheet_name, sheet_rows))

    ranked = sorted(
        candidates,
        key=lambda item: (item.score, item.transaction_row_count),
        reverse=True,
    )
    if not ranked or ranked[0].score <= 0 or ranked[0].header_row_index is None:
        return _failure_extraction(
            candidate_sheet_names=sheet_names,
            excel_format=excel_format,
            matched_field_count=0,
            parser_version=parser_version,
            reason_code=EXCEL_EMPTY_SHEET,
            selected_sheet_name=None,
        )

    best = ranked[0]
    tied = [
        candidate
        for candidate in ranked
        if candidate.score == best.score
        and candidate.transaction_row_count == best.transaction_row_count
    ]
    if len(tied) > 1:
        return _failure_extraction(
            candidate_sheet_names=tuple(candidate.sheet_name for candidate in tied),
            excel_format=excel_format,
            matched_field_count=best.score,
            parser_version=parser_version,
            reason_code=EXCEL_MULTI_SHEET_AMBIGUOUS,
            selected_sheet_name=None,
        )

    csv_text = _candidate_to_csv(best)
    return BankStatementExcelExtraction(
        file_text=csv_text,
        trace=_trace(
            candidate_sheet_names=sheet_names,
            excel_format=excel_format,
            matched_field_count=best.score,
            parser_version=parser_version,
            reason_code=None,
            selected_sheet_name=best.sheet_name,
            transaction_row_count=best.transaction_row_count,
        ),
    )


def _sheet_candidate(sheet_name: str, rows: Sequence[Sequence[object]]) -> _SheetCandidate:
    normalized_rows = tuple(_row_values(row) for row in rows)
    best_header_index: int | None = None
    best_score = 0
    best_transaction_rows = 0

    for index, row in enumerate(normalized_rows):
        if not any(value for value in row):
            continue
        mapping = resolve_csv_column_mapping(value or "" for value in row)
        header_map = mapping.header_map
        has_date = "date" in header_map
        has_amount = "amount" in header_map or (
            "debit" in header_map and "credit" in header_map
        )
        score = 0
        if has_date:
            score += 4
        if has_amount:
            score += 4
        if "description" in header_map:
            score += 2
        if "reference" in header_map:
            score += 1
        transaction_rows = _non_empty_row_count(normalized_rows[index + 1 :])
        if has_date and has_amount:
            score += min(transaction_rows, 10)
        if score > best_score:
            best_header_index = index
            best_score = score
            best_transaction_rows = transaction_rows

    return _SheetCandidate(
        sheet_name=sheet_name,
        header_row_index=best_header_index,
        rows=normalized_rows,
        score=best_score,
        transaction_row_count=best_transaction_rows,
    )


def _candidate_to_csv(candidate: _SheetCandidate) -> str:
    assert candidate.header_row_index is not None
    rows = candidate.rows[candidate.header_row_index :]
    buffer = StringIO()
    writer = csv.writer(buffer)
    # 中文注释：Excel 的工作簿/工作表读取只负责把单元格原值转换成表格文本；
    # 之后仍交给 `_parse_delimited_text` 复用 CSV 的列映射、日期/金额归一化
    # 和 checker，避免 Excel 形成第二套财务解析口径。
    for row in rows:
        if any(value for value in row):
            writer.writerow(["" if value is None else value for value in row])
    return buffer.getvalue()


def _row_values(row: Sequence[object]) -> tuple[str | None, ...]:
    return tuple(_cell_value(cell) for cell in row)


def _cell_value(value: object) -> str | None:
    if value is None:
        return None
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return str(isoformat())
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value)
    text = str(value).strip()
    return text or None


def _non_empty_row_count(rows: Sequence[Sequence[str | None]]) -> int:
    return sum(1 for row in rows if any(value for value in row))


def _failure_extraction(
    *,
    candidate_sheet_names: Sequence[str],
    excel_format: str,
    parser_version: str,
    reason_code: str,
    selected_sheet_name: str | None,
    diagnostic: str | None = None,
    matched_field_count: int = 0,
) -> BankStatementExcelExtraction:
    return BankStatementExcelExtraction(
        file_text="",
        reason_code=reason_code,
        trace=_trace(
            candidate_sheet_names=tuple(candidate_sheet_names),
            diagnostic=diagnostic,
            excel_format=excel_format,
            matched_field_count=matched_field_count,
            parser_version=parser_version,
            reason_code=reason_code,
            selected_sheet_name=selected_sheet_name,
            transaction_row_count=0,
        ),
    )


def _trace(
    *,
    candidate_sheet_names: Sequence[str],
    excel_format: str,
    matched_field_count: int,
    parser_version: str,
    reason_code: str | None,
    selected_sheet_name: str | None,
    transaction_row_count: int,
    diagnostic: str | None = None,
) -> dict[str, object]:
    trace: dict[str, object] = {
        "trace_type": "deterministic_bank_statement_excel_parse",
        "candidate_sheet_names": list(candidate_sheet_names),
        "selected_sheet_name": selected_sheet_name,
        "matched_field_count": matched_field_count,
        "transaction_row_count": transaction_row_count,
        "excel_format": excel_format,
        "parser_version": parser_version,
        "reason_code": reason_code,
    }
    if diagnostic is not None:
        trace["diagnostic"] = diagnostic
    return trace


def _excel_format(*, source_filename: str | None, mime_type: str | None) -> str:
    lowered_name = (source_filename or "").lower()
    normalized_mime_type = (mime_type or "").lower().split(";", maxsplit=1)[0].strip()
    if lowered_name.endswith(".xls") or normalized_mime_type == "application/vnd.ms-excel":
        return "xls"
    return "xlsx"


def _parser_version() -> str:
    try:
        return version("python-calamine")
    except PackageNotFoundError:
        return "unknown"
