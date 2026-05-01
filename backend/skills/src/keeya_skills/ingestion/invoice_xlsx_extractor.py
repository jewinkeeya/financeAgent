from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from io import BytesIO
from pathlib import Path

from python_calamine import CalamineError, load_workbook

from keeya_skills.ingestion.invoice_european_text_parser import (
    extract_european_invoice_text_values,
)
from keeya_skills.ingestion.invoice_line_item_parser import (
    extract_invoice_line_items_from_sources,
)
from keeya_skills.ingestion.invoice_service_provider_trace import (
    DETERMINISTIC_XLSX_PARSE_TRACE_TYPE,
    _deterministic_xlsx_parse_trace,
)

EXCEL_PARSE_FAIL = "EXCEL_PARSE_FAIL"
INVOICE_XLSX_NO_INVOICE_FIELDS = "INVOICE_XLSX_NO_INVOICE_FIELDS"
INVOICE_XLSX_AMBIGUOUS_LAYOUT = "INVOICE_XLSX_AMBIGUOUS_LAYOUT"

EXCEL_MIME_TYPES = frozenset(
    {
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }
)

_XLS_MIME_TYPE = "application/vnd.ms-excel"
_XLSX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_MATERIAL_FIELD_KEYS = frozenset(
    {
        "supplier_name",
        "buyer_name",
        "invoice_number",
        "invoice_date",
        "due_date",
        "amount_ht",
        "tva_rate",
        "tva_amount",
        "amount_ttc",
        "currency",
        "document_kind",
        "supplier_siren",
        "supplier_tva_no",
        "supplier_address",
        "line_items",
    }
)
_MIN_SHEET_SCORE = 2

_FIELD_LABELS: Mapping[str, tuple[str, ...]] = {
    "supplier_name": (
        "vendor",
        "seller",
        "supplier",
        "merchant",
        "fournisseur",
        "vendeur",
        "emetteur",
        "issuer",
    ),
    "buyer_name": (
        "buyer",
        "customer",
        "client",
        "bill to",
        "billed to",
        "acheteur",
        "destinataire",
    ),
    "invoice_number": (
        "invoice number",
        "invoice no",
        "invoice nr",
        "receipt number",
        "ticket number",
        "facture no",
        "facture nr",
        "numero facture",
        "num facture",
        "n facture",
        "no facture",
    ),
    "invoice_date": (
        "invoice date",
        "receipt date",
        "issue date",
        "issued date",
        "date facture",
        "date",
    ),
    "due_date": (
        "due date",
        "payment due",
        "echeance",
        "date echeance",
    ),
    "amount_ht": (
        "amount ht",
        "montant ht",
        "total ht",
        "subtotal",
        "net amount",
        "hors taxe",
        "tax excluded",
    ),
    "tva_amount": (
        "vat amount",
        "tva amount",
        "tax amount",
        "montant tva",
        "pvn amount",
        "vat",
        "tva",
        "pvn",
    ),
    "amount_ttc": (
        "total ttc",
        "amount ttc",
        "montant ttc",
        "grand total",
        "amount due",
        "total amount",
        "total",
        "paid",
    ),
    "currency": (
        "currency",
        "devise",
        "monnaie",
    ),
    "document_kind": (
        "document",
        "document type",
        "type",
        "kind",
    ),
}

_DOCUMENT_RECEIPT_TOKENS = frozenset({"receipt", "ticket", "recu", "recu fiscal"})
_DOCUMENT_INVOICE_TOKENS = frozenset({"invoice", "facture"})


@dataclass(frozen=True, slots=True)
class XlsxInvoiceExtraction:
    raw_values: dict[str, object]
    trace: dict[str, object]
    reason_code: str | None = None


@dataclass(frozen=True, slots=True)
class _SheetCandidate:
    sheet_name: str
    raw_values: dict[str, object]
    matched_field_count: int


def extract_invoice_fields_from_xlsx(
    file_bytes: bytes,
    *,
    source_filename: str | None,
    mime_type: str | None,
) -> XlsxInvoiceExtraction:
    """从 Excel workbook 中确定性抽取 invoice/receipt raw 候选字段。"""

    excel_format = _excel_format(source_filename=source_filename, mime_type=mime_type)
    parser_version = _parser_version()
    try:
        workbook = load_workbook(BytesIO(file_bytes))
        sheet_names = list(workbook.sheet_names)
    except (CalamineError, OSError, ValueError) as exc:
        return _failure_extraction(
            excel_format=excel_format,
            parser_version=parser_version,
            reason_code=EXCEL_PARSE_FAIL,
            selected_sheet_name=None,
            diagnostic=type(exc).__name__,
        )

    candidates: list[_SheetCandidate] = []
    for sheet_name in sheet_names:
        try:
            rows = workbook.get_sheet_by_name(sheet_name).to_python()
        except (CalamineError, ValueError):
            continue
        candidate = _extract_sheet_candidate(sheet_name, rows)
        candidates.append(candidate)

    ranked_candidates = sorted(
        candidates,
        key=lambda candidate: candidate.matched_field_count,
        reverse=True,
    )
    if not ranked_candidates or ranked_candidates[0].matched_field_count < _MIN_SHEET_SCORE:
        return _failure_extraction(
            candidate_sheet_names=sheet_names,
            excel_format=excel_format,
            matched_field_count=0,
            parser_version=parser_version,
            reason_code=INVOICE_XLSX_NO_INVOICE_FIELDS,
            selected_sheet_name=None,
        )

    best_candidate = ranked_candidates[0]
    tied_candidates = [
        candidate
        for candidate in ranked_candidates
        if candidate.matched_field_count == best_candidate.matched_field_count
    ]
    if len(tied_candidates) > 1:
        return _failure_extraction(
            candidate_sheet_names=[candidate.sheet_name for candidate in tied_candidates],
            excel_format=excel_format,
            matched_field_count=best_candidate.matched_field_count,
            parser_version=parser_version,
            reason_code=INVOICE_XLSX_AMBIGUOUS_LAYOUT,
            selected_sheet_name=None,
        )

    raw_values = dict(best_candidate.raw_values)
    raw_values["parsing_notes"] = DETERMINISTIC_XLSX_PARSE_TRACE_TYPE
    return XlsxInvoiceExtraction(
        raw_values=raw_values,
        trace=_deterministic_xlsx_parse_trace(
            candidate_sheet_names=[candidate.sheet_name for candidate in ranked_candidates],
            excel_format=excel_format,
            matched_field_count=best_candidate.matched_field_count,
            parser_version=parser_version,
            reason_code=None,
            selected_sheet_name=best_candidate.sheet_name,
        ),
        reason_code=None,
    )


def is_invoice_excel_mime_type(mime_type: str | None) -> bool:
    return _normalized_mime_type(mime_type) in EXCEL_MIME_TYPES


def _extract_sheet_candidate(sheet_name: str, rows: Sequence[Sequence[object]]) -> _SheetCandidate:
    raw_values: dict[str, object] = {}
    normalized_rows = [_row_values(row) for row in rows]

    # 中文注释：Excel 凭证常见两种形态：左列 label/右列 value，以及一行
    # 表头后一行值。这里只做显式标签邻格提取，不从自由文本或文件名猜财务事实。
    _extract_label_value_rows(raw_values, normalized_rows)
    _extract_header_value_rows(raw_values, normalized_rows)
    _extract_pdf_like_invoice_values(raw_values, normalized_rows)
    _backfill_document_kind(raw_values, sheet_name=sheet_name, rows=normalized_rows)

    matched_field_count = sum(
        1
        for key, value in raw_values.items()
        if key in _MATERIAL_FIELD_KEYS and not _is_blank_cell(value)
    )
    return _SheetCandidate(
        sheet_name=sheet_name,
        raw_values=raw_values,
        matched_field_count=matched_field_count,
    )


def _extract_pdf_like_invoice_values(
    raw_values: dict[str, object],
    rows: Sequence[Sequence[object]],
) -> None:
    """用电子 PDF 文本层同源规则补齐稀疏 Excel 发票版式。"""

    text_lines = _sheet_text_lines(rows)
    if not text_lines:
        return
    sheet_text = "\n".join(text_lines)

    # 中文注释：真实 `.xls` 发票常是 Excel 版 PDF 版式，字段并不总在 label
    # 邻格里。这里把单元格原值展开成 text-layer/table-layer，再复用 PDF 解析器
    # 的多语言发票号、日期、总额、税率和供应商规则；所有值仍来自 workbook，
    # 不从文件名或模型输出推断财务事实。
    pdf_like_values = extract_european_invoice_text_values(sheet_text, tables=[rows])
    _backfill_values(raw_values, pdf_like_values)

    explicit_values = {
        "supplier_name": _extract_seller_name(rows),
        "buyer_name": _extract_buyer_name(rows),
        "invoice_number": _extract_invoice_number_from_text(text_lines),
        "invoice_date": _extract_invoice_date_from_rows(rows),
        "due_date": _extract_due_date_from_rows(rows),
        "amount_ttc": _extract_explicit_total_amount(rows, text_lines),
        "currency": _extract_currency_from_rows(rows, sheet_text),
        "line_items": extract_invoice_line_items_from_sources(
            {"ocr_tables": [rows]},
            text=sheet_text,
        ),
    }
    _backfill_values(raw_values, explicit_values)

    # 中文注释：显式总额行比表格里的 “Total product/Total” 更接近发票级
    # `amount_ttc`。例如历史 `.xls` 中明细合计单元格可能残留编辑错误，
    # 但同一页底部的 `TOTAL AMOUNT INVOICE` 是用户可见的正式汇总行。
    explicit_total = explicit_values.get("amount_ttc")
    if explicit_total not in (None, "", [], {}):
        raw_values["amount_ttc"] = explicit_total
    currency = explicit_values.get("currency")
    if currency not in (None, "", [], {}):
        raw_values["currency"] = currency


def _sheet_text_lines(rows: Sequence[Sequence[object]]) -> list[str]:
    text_lines: list[str] = []
    for row in rows:
        line = " ".join(_cell_text(cell) for cell in row if not _is_blank_cell(cell))
        if line:
            text_lines.append(line)
    return text_lines


def _backfill_values(
    raw_values: dict[str, object],
    values: Mapping[str, object],
) -> None:
    for key, value in values.items():
        if key not in _MATERIAL_FIELD_KEYS:
            continue
        if value in (None, "", [], {}):
            continue
        current_value = raw_values.get(key)
        if current_value in (None, "", [], {}):
            raw_values[key] = value


def _extract_seller_name(rows: Sequence[Sequence[object]]) -> str | None:
    return _extract_section_value(rows, section_labels=("seller", "piegadatajs"))


def _extract_buyer_name(rows: Sequence[Sequence[object]]) -> str | None:
    return _extract_section_value(rows, section_labels=("customer", "sanemejs", "buyer"))


def _extract_section_value(
    rows: Sequence[Sequence[object]],
    *,
    section_labels: Sequence[str],
) -> str | None:
    for row_index, row in enumerate(rows):
        cells = [_cell_text(cell) for cell in row]
        for column_index, cell in enumerate(cells):
            normalized = _normalize_label(cell)
            if normalized not in section_labels:
                continue
            same_row_value = _first_clean_business_name(cells[column_index + 1 :])
            if same_row_value is not None:
                return same_row_value
            for next_row in rows[row_index + 1 : row_index + 4]:
                next_value = _first_clean_business_name(_cell_text(cell) for cell in next_row)
                if next_value is not None:
                    return next_value
    return None


def _first_clean_business_name(values: Iterable[str]) -> str | None:
    for value in values:
        text = _cell_text(value).strip(" ,:：")
        if not text:
            continue
        normalized = _normalize_label(text)
        if normalized in {
            "seller",
            "customer",
            "buyer",
            "piegadatajs",
            "sanemejs",
            "adrese",
            "legal address",
            "reg number",
            "vat number",
            "pvn reg nr",
            "n konts",
        }:
            continue
        if re.search(r"\b(?:bank|account|swift|date|currency|rate)\b", normalized):
            continue
        return text[:160]
    return None


def _extract_invoice_number_from_text(lines: Sequence[str]) -> str | None:
    for line in lines[:12]:
        normalized = _normalize_label(line)
        if not any(
            marker in normalized
            for marker in ("invoice", "facture", "fakturrekins", "rekins", "kredit rekins")
        ):
            continue
        match = re.search(
            r"(?:nr\.?|no\.?|number|#)\s*[:#.]?\s*([A-Z0-9][A-Z0-9/_-]+)",
            line,
            flags=re.IGNORECASE,
        )
        if match is not None:
            return match.group(1).strip()
    return None


def _extract_invoice_date_from_rows(rows: Sequence[Sequence[object]]) -> object | None:
    return _extract_value_after_label(rows, label_markers=("date",))


def _extract_due_date_from_rows(rows: Sequence[Sequence[object]]) -> object | None:
    return _extract_value_after_label(
        rows,
        label_markers=("date of payment till", "due date", "payment due", "apmaksas datums"),
    )


def _extract_value_after_label(
    rows: Sequence[Sequence[object]],
    *,
    label_markers: Sequence[str],
) -> object | None:
    for row in rows:
        for column_index, cell in enumerate(row):
            normalized = _normalize_label(_cell_text(cell))
            if not any(marker in normalized for marker in label_markers):
                continue
            value = _first_non_empty_cell(row[column_index + 1 :])
            if value is not None:
                return value
    return None


def _extract_explicit_total_amount(
    rows: Sequence[Sequence[object]],
    text_lines: Sequence[str],
) -> object | None:
    for row in rows:
        cells = [_cell_text(cell) for cell in row]
        joined = " ".join(cell for cell in cells if cell)
        normalized = _normalize_label(joined)
        if not _is_invoice_total_label(normalized):
            continue
        value = _last_amount_cell(cells)
        if value is not None:
            return value

    for line in text_lines:
        if not _is_invoice_total_label(_normalize_label(line)):
            continue
        value = _last_amount_text(line)
        if value is not None:
            return value
    return None


def _is_invoice_total_label(normalized_text: str) -> bool:
    return any(
        marker in normalized_text
        for marker in (
            "total amount invoice",
            "kopeja summa",
            "kopa apmaksai",
            "summa apmaksai",
            "grand total",
            "amount due",
            "total ttc",
        )
    )


def _last_amount_cell(cells: Sequence[str]) -> str | float | None:
    for value in reversed(cells):
        amount = _last_amount_text(value)
        if amount is not None:
            return amount
    return None


def _last_amount_text(value: str) -> str | None:
    matches = [
        match.group(0).strip().replace("’", "")
        for match in re.finditer(r"[-+]?[0-9][0-9 .,'’]*(?:[,.][0-9]{2,3})?", value)
    ]
    return matches[-1] if matches else None


def _extract_currency_from_rows(rows: Sequence[Sequence[object]], text: str) -> str | None:
    text_currency = _currency_from_text(text)
    if text_currency is not None:
        return text_currency

    for row in rows:
        cells = [_cell_text(cell) for cell in row]
        for column_index, cell in enumerate(cells):
            if _normalize_label(cell) != "currency":
                continue
            joined = "".join(
                candidate.strip().upper()
                for candidate in cells[column_index + 1 : column_index + 5]
                if candidate.strip()
            )
            currency = _currency_from_text(joined)
            if currency is not None:
                return currency
    return None


def _currency_from_text(text: str) -> str | None:
    if "€" in text:
        return "EUR"
    match = re.search(r"\b(EUR|USD|GBP|CHF)\b", text, flags=re.IGNORECASE)
    if match is not None:
        return match.group(1).upper()
    compact = re.sub(r"[^A-Za-z]+", "", text).upper()
    if compact.startswith("EUR"):
        return "EUR"
    return None


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _extract_label_value_rows(
    raw_values: dict[str, object],
    rows: Sequence[Sequence[object]],
) -> None:
    for row in rows:
        for column_index, cell in enumerate(row):
            field_name = _field_for_label(cell)
            if field_name is None or field_name in raw_values:
                continue
            value = _first_non_empty_cell(row[column_index + 1 :])
            if value is None:
                continue
            raw_values[field_name] = _coerce_field_value(field_name=field_name, value=value)


def _extract_header_value_rows(
    raw_values: dict[str, object],
    rows: Sequence[Sequence[object]],
) -> None:
    for row_index, row in enumerate(rows[:-1]):
        labeled_columns = [
            (column_index, field_name)
            for column_index, cell in enumerate(row)
            if (field_name := _field_for_label(cell)) is not None
        ]
        if len(labeled_columns) < 2:
            continue
        value_row = rows[row_index + 1]
        for column_index, field_name in labeled_columns:
            if field_name in raw_values or column_index >= len(value_row):
                continue
            value = value_row[column_index]
            if _is_blank_cell(value):
                continue
            raw_values[field_name] = _coerce_field_value(field_name=field_name, value=value)


def _backfill_document_kind(
    raw_values: dict[str, object],
    *,
    sheet_name: str,
    rows: Sequence[Sequence[object]],
) -> None:
    if not _is_blank_cell(raw_values.get("document_kind")):
        raw_values["document_kind"] = _coerce_document_kind(raw_values["document_kind"])
        return
    text = " ".join(
        str(cell)
        for row in rows[:20]
        for cell in row[:10]
        if not _is_blank_cell(cell)
    )
    text = f"{sheet_name} {text}"
    normalized_text = _normalize_label(text)
    if any(token in normalized_text for token in _DOCUMENT_RECEIPT_TOKENS):
        raw_values["document_kind"] = "receipt"
    elif any(token in normalized_text for token in _DOCUMENT_INVOICE_TOKENS):
        raw_values["document_kind"] = "facture"


def _field_for_label(value: object) -> str | None:
    if _is_blank_cell(value):
        return None
    normalized_label = _normalize_label(str(value))
    for field_name, labels in _FIELD_LABELS.items():
        for label in labels:
            if _label_matches(normalized_label, label):
                return field_name
    return None


def _label_matches(normalized_label: str, label: str) -> bool:
    normalized_expected = _normalize_label(label)
    if normalized_label == normalized_expected:
        return True
    return bool(re.fullmatch(rf"{re.escape(normalized_expected)}\s*[:#]?", normalized_label))


def _row_values(row: Sequence[object]) -> list[object]:
    values = list(row)
    while values and _is_blank_cell(values[-1]):
        values.pop()
    return values


def _first_non_empty_cell(cells: Sequence[object]) -> object | None:
    for cell in cells:
        if not _is_blank_cell(cell):
            return cell
    return None


def _is_blank_cell(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return False


def _coerce_document_kind(value: object) -> str:
    normalized_value = _normalize_label(str(value))
    if any(token in normalized_value for token in _DOCUMENT_RECEIPT_TOKENS):
        return "receipt"
    if any(token in normalized_value for token in _DOCUMENT_INVOICE_TOKENS):
        return "facture"
    return str(value).strip()


def _coerce_field_value(*, field_name: str, value: object) -> object:
    if field_name == "document_kind":
        return _coerce_document_kind(value)
    return value


def _normalize_label(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    ascii_text = "".join(
        character for character in normalized if not unicodedata.combining(character)
    )
    return re.sub(r"\s+", " ", re.sub(r"[^0-9A-Za-z]+", " ", ascii_text)).strip().casefold()


def _failure_extraction(
    *,
    excel_format: str,
    parser_version: str,
    reason_code: str,
    selected_sheet_name: str | None,
    candidate_sheet_names: Sequence[str] = (),
    diagnostic: str | None = None,
    matched_field_count: int = 0,
) -> XlsxInvoiceExtraction:
    trace = _deterministic_xlsx_parse_trace(
        candidate_sheet_names=candidate_sheet_names,
        excel_format=excel_format,
        matched_field_count=matched_field_count,
        parser_version=parser_version,
        reason_code=reason_code,
        selected_sheet_name=selected_sheet_name,
    )
    if diagnostic is not None:
        trace["diagnostic"] = diagnostic
    return XlsxInvoiceExtraction(raw_values={}, trace=trace, reason_code=reason_code)


def _excel_format(*, source_filename: str | None, mime_type: str | None) -> str:
    suffix = Path(source_filename or "").suffix.casefold()
    normalized_mime_type = _normalized_mime_type(mime_type)
    if suffix == ".xls" or normalized_mime_type == _XLS_MIME_TYPE:
        return "xls"
    if suffix == ".xlsx" or normalized_mime_type == _XLSX_MIME_TYPE:
        return "xlsx"
    return "unknown"


def _normalized_mime_type(mime_type: str | None) -> str:
    return (mime_type or "").split(";", 1)[0].strip().casefold()


def _parser_version() -> str:
    try:
        return version("python-calamine")
    except PackageNotFoundError:
        return "unknown"
