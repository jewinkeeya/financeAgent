from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from datetime import date

TablePayload = Sequence[Sequence[object | None]]

_VAT_NUMBER_PATTERN = re.compile(r"\b[A-Z]{2}(?=[A-Z0-9]{8,14}\b)(?=[A-Z0-9]*\d)[A-Z0-9]{8,14}\b")
_REGISTRATION_PATTERN = re.compile(
    r"(?:personas\s+kods\s*/\s*)?re[ģg]\.?\s*nr\.?\s*[:：]?\s*([A-Z]{0,2}\d{6,14})",
    flags=re.IGNORECASE,
)
_AMOUNT_PATTERN = re.compile(r"[-+]?[0-9][0-9 .,'’]*(?:[,.]\d{2,3})?")

_INVOICE_DATE_LABELS = (
    "rekina izrakstisanas datums",
    "rekina datums",
    "invoice date",
    "date de facture",
)
_DUE_DATE_LABELS = (
    "apmaksat lidz",
    "apmaksas datums",
    "due date",
    "payment due",
)
_AMOUNT_HT_LABELS = (
    "ar pvn apliekama summa",
    "summa bez pvn",
    "cena bez pvn",
    "amount ht",
    "total ht",
)
_AMOUNT_TTC_LABELS = (
    "kopa apmaksai",
    "kopeja summa",
    "summa apmaksai",
    "amount payable",
    "amount due",
    "grand total",
    "total ttc",
    "total amount",
)
_SUPPLIER_LABELS = (
    "piegadatajs",
    "seller",
    "supplier",
    "vendor",
)
_PAYMENT_RECIPIENT_LABELS = (
    "sanemejs",
    "anemejs",
)
_ADDRESS_MARKERS = (
    " adrese",
    " iela",
    " gatve",
    " bulvaris",
    " prospekts",
    " lv-",
)
_MONTHS = {
    "janvaris": 1,
    "janvari": 1,
    "februaris": 2,
    "februari": 2,
    "marts": 3,
    "marta": 3,
    "aprilis": 4,
    "aprili": 4,
    "maijs": 5,
    "maija": 5,
    "junijs": 6,
    "junija": 6,
    "julijs": 7,
    "julija": 7,
    "augusts": 8,
    "augusta": 8,
    "septembris": 9,
    "septembri": 9,
    "oktobris": 10,
    "oktobri": 10,
    "oktombri": 10,
    "novembris": 11,
    "novembri": 11,
    "decembris": 12,
    "decembri": 12,
}


def extract_european_invoice_text_values(
    text: str,
    *,
    tables: Sequence[TablePayload] | None = None,
) -> dict[str, object]:
    """从 OCR/PDF 文本层中抽取欧洲发票的确定性候选字段。"""

    lines = [_clean_text(line) for line in text.splitlines() if _clean_text(line)]
    if not lines:
        return {}

    supplier_tva_no = _extract_supplier_vat_number(lines)
    values: dict[str, object] = {
        "supplier_name": _extract_supplier_name(lines, tables=tables),
        "supplier_siren": _extract_supplier_registration_number(lines, supplier_tva_no),
        "supplier_tva_no": supplier_tva_no,
        "supplier_address": _extract_supplier_address(lines),
        "invoice_number": _extract_invoice_number(lines),
        "invoice_date": _extract_invoice_date(lines),
        "due_date": _extract_due_date(lines),
        "amount_ht": _extract_labeled_amount(lines, _AMOUNT_HT_LABELS),
        "tva_rate": _extract_tva_rate(lines),
        "tva_amount": _extract_tva_amount(lines),
        "amount_ttc": _extract_labeled_amount(lines, _AMOUNT_TTC_LABELS),
        "currency": _extract_currency(text),
        "document_kind": _extract_document_kind(lines),
    }
    return {key: value for key, value in values.items() if value not in (None, "", [], {})}


def _extract_supplier_name(
    lines: Sequence[str],
    *,
    tables: Sequence[TablePayload] | None,
) -> str | None:
    table_name = _extract_supplier_name_from_tables(tables)
    if table_name is not None:
        return table_name

    for labels in (_SUPPLIER_LABELS, _PAYMENT_RECIPIENT_LABELS):
        for line in lines:
            folded = _fold(line)
            if not _contains_any(folded, labels):
                continue
            name = _clean_supplier_name(_text_after_first_label(line, labels))
            if name is not None:
                return name
    return None


def _extract_supplier_name_from_tables(tables: Sequence[TablePayload] | None) -> str | None:
    if tables is None:
        return None

    fallback_name: str | None = None
    for table in tables:
        for row in table:
            cells = [_clean_cell(cell) for cell in row]
            for index, cell in enumerate(cells):
                folded = _fold(cell)
                if _contains_any(folded, _SUPPLIER_LABELS):
                    name = _clean_supplier_name(_first_non_empty(cells[index + 1 :]))
                    if name is not None:
                        return name
                if _contains_any(folded, _PAYMENT_RECIPIENT_LABELS):
                    name = _clean_supplier_name(_first_non_empty(cells[index + 1 :]))
                    if name is not None and fallback_name is None:
                        fallback_name = name
    return fallback_name


def _extract_supplier_registration_number(
    lines: Sequence[str], vat_number: str | None
) -> str | None:
    candidates: list[tuple[int, str]] = []
    for line in lines:
        folded = _fold(line)
        for match in _REGISTRATION_PATTERN.finditer(line):
            registration = _strip_country_prefix(match.group(1))
            if registration is None:
                continue
            priority = 2
            if _contains_any(folded, _SUPPLIER_LABELS + _PAYMENT_RECIPIENT_LABELS):
                priority = 0
            elif "juridiska adrese" in folded:
                priority = 1
            elif "maksatajs" in folded or "buyer" in folded:
                priority = 5
            candidates.append((priority, registration))

    if candidates:
        return sorted(candidates, key=lambda item: item[0])[0][1]
    if vat_number is not None:
        return _strip_country_prefix(vat_number)
    return None


def _extract_supplier_vat_number(lines: Sequence[str]) -> str | None:
    candidates: list[tuple[int, str]] = []
    for line in lines:
        folded = _fold(line)
        for match in _VAT_NUMBER_PATTERN.finditer(line.upper()):
            value = match.group(0)
            priority = 4
            if "juridiska adrese" in folded or ("pvn" in folded and "reg" in folded):
                priority = 0
            elif _contains_any(folded, _SUPPLIER_LABELS + _PAYMENT_RECIPIENT_LABELS):
                priority = 1
            elif "pvn" in folded:
                priority = 2
            if "maksatajs" in folded or "buyer" in folded or "personas kods" in folded:
                priority += 4
            candidates.append((priority, value))
    if not candidates:
        return None
    return sorted(candidates, key=lambda item: item[0])[0][1]


def _extract_supplier_address(lines: Sequence[str]) -> str | None:
    for line in lines:
        folded = _fold(line)
        if "juridiska adrese" not in folded:
            continue
        address = re.sub(
            r"^.*?juridisk[āa]\s+adrese\s*[:：]?\s*",
            "",
            line,
            flags=re.IGNORECASE,
        )
        address = re.split(r",?\s*PVN\b", address, maxsplit=1, flags=re.IGNORECASE)[0]
        cleaned = _clean_text(address).strip(" ,")
        if cleaned:
            return cleaned
    return None


def _extract_invoice_number(lines: Sequence[str]) -> str | None:
    for line in lines:
        folded = _fold(line)
        if not (
            "fakturrekins" in folded
            or "rekins nr" in folded
            or "rekina nr" in folded
            or "invoice no" in folded
            or "invoice number" in folded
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


def _extract_invoice_date(lines: Sequence[str]) -> str | None:
    labeled_date = _extract_numeric_date_after_labels(lines, _INVOICE_DATE_LABELS)
    if labeled_date is not None:
        return labeled_date

    for line in lines:
        folded = _fold(line)
        if _contains_any(folded, _DUE_DATE_LABELS):
            continue
        month_date = _extract_latvian_month_date(line)
        if month_date is not None:
            return month_date
    return None


def _extract_due_date(lines: Sequence[str]) -> str | None:
    labeled_date = _extract_numeric_date_after_labels(lines, _DUE_DATE_LABELS)
    if labeled_date is not None:
        return labeled_date

    for line in lines:
        folded = _fold(line)
        if not _contains_any(folded, _DUE_DATE_LABELS):
            continue
        month_date = _extract_latvian_month_date(line)
        if month_date is not None:
            return month_date
    return None


def _extract_numeric_date_after_labels(lines: Sequence[str], labels: Sequence[str]) -> str | None:
    for line in lines:
        folded = _fold(line)
        if not _contains_any(folded, labels):
            continue
        match = re.search(r"(\d{1,2}[./-]\d{1,2}[./-]\d{2,4})\.?", line)
        if match is None:
            match = re.search(r"(\d{4}[./-]\d{1,2}[./-]\d{1,2})\.?", line)
        if match is not None:
            return match.group(1).rstrip(".")
    return None


def _extract_latvian_month_date(line: str) -> str | None:
    match = re.search(
        r"(?P<year>\d{4})\s*\.\s*gada\s+(?P<day>\d{1,2})\s*[.,]?\s*(?P<month>[^\W\d_]+)",
        line,
        flags=re.IGNORECASE,
    )
    if match is None:
        return None

    month = _MONTHS.get(_fold(match.group("month")))
    if month is None:
        return None
    try:
        parsed_date = date(int(match.group("year")), month, int(match.group("day")))
    except ValueError:
        return None
    return parsed_date.isoformat()


def _extract_labeled_amount(lines: Sequence[str], labels: Sequence[str]) -> str | None:
    for line in lines:
        if not _contains_any(_fold(line), labels):
            continue
        amount = _last_amount_text(line)
        if amount is not None:
            return amount
    return None


def _extract_tva_rate(lines: Sequence[str]) -> str | None:
    for line in lines:
        if _looks_like_vat_identifier_line(line):
            continue
        match = re.search(
            r"\b(?:PVN|VAT|TVA)\b\s*([0-9]{1,2}(?:[,.][0-9]+)?)\s*%", line, flags=re.IGNORECASE
        )
        if match is not None:
            return match.group(1)
    return None


def _extract_tva_amount(lines: Sequence[str]) -> str | None:
    for line in lines:
        if _looks_like_vat_identifier_line(line):
            continue
        match = re.search(
            r"\b(?:PVN|VAT|TVA)\b\s*[0-9]{1,2}(?:[,.][0-9]+)?\s*%\s*[:：]?\s*([0-9][0-9 .,'’]*)",
            line,
            flags=re.IGNORECASE,
        )
        if match is not None:
            return match.group(1).strip()
    return None


def _looks_like_vat_identifier_line(line: str) -> bool:
    folded = _fold(line)
    return "pvn" in folded and (
        "reg" in folded
        or "nr" in folded
        or "kods" in folded
        or "number" in folded
        or "identifier" in folded
    )


def _extract_currency(text: str) -> str | None:
    if "€" in text:
        return "EUR"
    match = re.search(r"\b(EUR|USD|GBP|CHF)\b", text, flags=re.IGNORECASE)
    if match is None:
        return None
    return match.group(1).upper()


def _extract_document_kind(lines: Sequence[str]) -> str | None:
    folded_text = "\n".join(_fold(line) for line in lines)
    if "fakturrekins" in folded_text or "rekins nr" in folded_text:
        return "invoice"
    if "facture" in folded_text:
        return "facture"
    if "invoice" in folded_text:
        return "invoice"
    return None


def _text_after_first_label(line: str, labels: Sequence[str]) -> str:
    folded = _fold(line)
    for label in labels:
        label_index = folded.find(label)
        if label_index < 0:
            continue
        # 中文注释：这里仅用于同一行的供应商名候选，折叠后的 label 和原文长度
        # 在拉脱维亚重音字符上不完全等长；用冒号优先切分能避免错位截断。
        if ":" in line:
            return line.split(":", 1)[1]
        return line[label_index + len(label) :]
    return line


def _clean_supplier_name(value: str | None) -> str | None:
    if value is None:
        return None
    text = _clean_text(value).strip(" ,:：")
    if not text:
        return None

    folded = _fold(text)
    folded_words = re.sub(r"[^a-z0-9/]+", " ", folded).strip()
    if folded_words in {"reg nr", "pvn reg nr", "n/konts"}:
        return None
    if re.fullmatch(
        r"(?:Re[ģg]\.?\s*Nr\.?|PVN\s+re[ģg]\.?\s*Nr\.?|N/konts)\.?", text, flags=re.IGNORECASE
    ):
        return None
    if _starts_with_address(folded):
        return None

    text = re.split(
        r"\s+(?:Personas\s+kods|Re[ģg]\.?\s*Nr\.?|PVN\b|Juridisk[āa]\s+adrese\b|N/konts\b)",
        text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    text = _cut_before_address_marker(text).strip(" ,:：")
    if not text:
        return None
    if _fold(text) in {"buyer", "sanemejs", "piegadatajs"}:
        return None
    return text[:160]


def _cut_before_address_marker(value: str) -> str:
    folded = _fold(value)
    street_match = re.search(r"\s+[^\s,]+\s+(?:iela|gatve|bulvaris|prospekts)\b", folded)
    if street_match is not None and street_match.start() > 0:
        return value[: street_match.start()]
    marker_positions = [
        folded.find(marker) for marker in _ADDRESS_MARKERS if folded.find(marker) > 0
    ]
    if not marker_positions:
        return value
    return value[: min(marker_positions)]


def _starts_with_address(folded: str) -> bool:
    return (
        folded.startswith("lv-")
        or folded.startswith("riga")
        or folded.startswith("latvija")
        or re.match(r"^[\w'’-]+\s+iela\b", folded) is not None
    )


def _strip_country_prefix(value: str) -> str | None:
    normalized = re.sub(r"\s+", "", value).upper()
    match = re.match(r"^[A-Z]{2}(\d{6,14})$", normalized)
    if match is not None:
        return match.group(1)
    if re.fullmatch(r"\d{6,14}", normalized):
        return normalized
    return None


def _last_amount_text(value: str) -> str | None:
    matches = [
        match.group(0).strip().replace("’", "")
        for match in _AMOUNT_PATTERN.finditer(value)
        if re.search(r"\d", match.group(0))
    ]
    if not matches:
        return None
    return matches[-1]


def _first_non_empty(values: Sequence[str]) -> str | None:
    for value in values:
        if value:
            return value
    return None


def _clean_cell(value: object | None) -> str:
    if value is None:
        return ""
    return _clean_text(str(value))


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _contains_any(value: str, markers: Sequence[str]) -> bool:
    return any(marker in value for marker in markers)


def _fold(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    without_marks = "".join(
        character for character in decomposed if not unicodedata.combining(character)
    )
    return re.sub(r"\s+", " ", without_marks).strip().casefold()
