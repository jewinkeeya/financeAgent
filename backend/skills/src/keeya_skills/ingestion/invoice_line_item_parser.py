from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation

LineItem = dict[str, object]
Table = list[list[object | None]]

_TABLE_ARGUMENT_KEYS = ("ocr_tables", "pdf_tables", "extracted_tables")

_DESCRIPTION_MARKERS = (
    "description",
    "nosaukums",
    "pakalpojums",
    "pakalpojumu",
    "tarifu plāns",
    "tarifu plans",
    "mēneša maksa",
    "menesa maksa",
    "ierīces mēneša maksa",
    "ierices menesa maksa",
    "darbu / pakalpojumu nosaukums",
    "produit",
    "designation",
    "désignation",
)
_QUANTITY_MARKERS = ("quantity", "qty", "pieces", "daudzums", "skaits", "quantité", "quantite")
_UNIT_PRICE_MARKERS = (
    "unit price",
    "price list",
    "vienības cena",
    "vienibas cena",
    "cena",
    "prix unitaire",
)
_AMOUNT_MARKERS = ("total product", "cena ar pvn", "summa", "amount", "montant", "total ht")
_TAX_RATE_MARKERS = ("pvn likme", "vat rate", "tva rate", "tax rate")
_SUMMARY_MARKERS = (
    "total",
    "total:",
    "kopā",
    "kopa",
    "opā",
    "opa",
    "kopā par",
    "kopa par",
    "opā par",
    "opa par",
    "kopsavilkums",
    "kopējā summa",
    "kopeja summa",
    "apmaksas summa",
    "samaksāts",
    "samaksats",
    "ar pvn apliekamā",
    "ar pvn apliekama",
    "pvn",
    "vat",
    "tva",
)


def extract_invoice_line_items_from_sources(
    arguments: Mapping[str, object],
    *,
    text: str | None,
) -> list[LineItem]:
    """从 OCR 同步输入中抽取 PRD08 line_items 候选值。

    中文注释：本模块只把 PDF/OCR 已经暴露出来的表格结构转成候选行项目，
    不从文件名、聊天说明或金额汇总行推断不存在的明细。返回值仍属于
    raw/normalized OCR 候选，是否写入 `invoices.line_items_json` 继续由
    checker PASS 后的 confirmation promotion 或人工确认决定。
    """

    table_line_items: list[LineItem] = []
    for table_payload in _table_payloads(arguments):
        # 中文注释：多页 PDF 和电信账单常把消费项目拆成多个同级表格。
        # 这里聚合所有可识别明细表；只在完全没有表格明细时才退回正文行解析。
        table_line_items.extend(_extract_line_items_from_table(table_payload))
    if table_line_items:
        return table_line_items

    if text is None:
        return []
    return _extract_line_items_from_text(text)


def _table_payloads(arguments: Mapping[str, object]) -> list[Table]:
    tables: list[Table] = []
    for key in _TABLE_ARGUMENT_KEYS:
        tables.extend(_coerce_table_payload(arguments.get(key)))
    return tables


def _coerce_table_payload(value: object) -> list[Table]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    if _looks_like_table(value):
        return [_normalize_table(value)]

    tables: list[Table] = []
    for item in value:
        if _looks_like_table(item):
            tables.append(_normalize_table(item))
        elif isinstance(item, Mapping):
            tables.extend(_coerce_table_payload(item.get("tables")))
    return tables


def _looks_like_table(value: object) -> bool:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return False
    rows = [item for item in value if isinstance(item, Sequence) and not isinstance(item, str)]
    if not rows:
        return False
    first_row = rows[0]
    return all(not isinstance(cell, Sequence) or isinstance(cell, str) for cell in first_row)


def _normalize_table(value: Sequence[object]) -> Table:
    table: Table = []
    for row in value:
        if not isinstance(row, Sequence) or isinstance(row, (str, bytes)):
            continue
        table.append([cell if cell is None or isinstance(cell, str) else str(cell) for cell in row])
    return table


def _extract_line_items_from_table(table: Table) -> list[LineItem]:
    header = _find_header(table)
    if header is None:
        return []

    header_index, column_map = header
    fallback_tax_rate = _fallback_tax_rate(table[header_index:])
    line_items: list[LineItem] = []
    for row in table[header_index + 1 :]:
        item = _line_item_from_row(
            row,
            column_map=column_map,
            fallback_tax_rate=fallback_tax_rate,
        )
        if item is not None:
            line_items.append(item)
    return line_items


def _find_header(table: Table) -> tuple[int, dict[str, int]] | None:
    for index, row in enumerate(table):
        cells = [_cell_text(cell) for cell in row]
        column_map = _column_map(cells)
        if "description" in column_map and "amount" in column_map:
            return index, column_map
    return None


def _column_map(header_cells: Sequence[str]) -> dict[str, int]:
    column_map: dict[str, int] = {}
    for index, cell in enumerate(header_cells):
        normalized = _normalize_header_text(cell)
        is_description_column = _contains_any(normalized, _DESCRIPTION_MARKERS)
        if "description" not in column_map and is_description_column:
            column_map["description"] = index
        if "quantity" not in column_map and _contains_any(normalized, _QUANTITY_MARKERS):
            column_map["quantity"] = index
        if "unit_price" not in column_map and _contains_any(normalized, _UNIT_PRICE_MARKERS):
            column_map["unit_price"] = index
        if (
            "amount" not in column_map
            and not is_description_column
            and _contains_any(normalized, _AMOUNT_MARKERS)
        ):
            column_map["amount"] = index
        if "tva_rate" not in column_map and _contains_any(normalized, _TAX_RATE_MARKERS):
            column_map["tva_rate"] = index
    return column_map


def _line_item_from_row(
    row: Sequence[object | None],
    *,
    column_map: Mapping[str, int],
    fallback_tax_rate: float | None,
) -> LineItem | None:
    description = _cell_text_at(row, column_map["description"])
    if not description or _is_summary_label(description):
        return None

    amount = _number_at(row, column_map.get("amount"))
    if amount is None:
        return _collapsed_service_line_item_from_row(
            row,
            fallback_tax_rate=fallback_tax_rate,
        )

    item: LineItem = {
        "description": description,
        "amount": amount,
    }
    quantity = _number_at(row, column_map.get("quantity"))
    if quantity is not None:
        item["quantity"] = quantity
    elif "quantity" not in column_map:
        item["quantity"] = 1.0
    unit_price = _number_at(row, column_map.get("unit_price"))
    if unit_price is not None:
        item["unit_price"] = unit_price
    tva_rate = _tax_rate_at(row, column_map.get("tva_rate"))
    if tva_rate is None:
        tva_rate = fallback_tax_rate
    if tva_rate is not None:
        item["tva_rate"] = tva_rate
    return _ordered_line_item(item)


def _fallback_tax_rate(rows: Sequence[Sequence[object | None]]) -> float | None:
    for row in rows:
        joined = " ".join(_cell_text(cell) for cell in row if _cell_text(cell))
        tax_rate = _tax_rate_from_text(joined)
        if tax_rate is not None:
            return tax_rate
    return None


def _extract_line_items_from_text(text: str) -> list[LineItem]:
    line_items: list[LineItem] = []
    previous_context: str | None = None
    for line in text.splitlines():
        item = _english_line_item_from_text_line(line) or _latvian_line_item_from_text_line(line)
        if item is not None:
            if previous_context is not None:
                item = _prepend_description_context(item, previous_context)
            line_items.append(item)
            previous_context = None
            continue
        previous_context = _line_item_context_candidate(line)
    return line_items


def _line_item_context_candidate(line: str) -> str | None:
    cleaned = _clean_description(line)
    if not cleaned or _is_summary_label(cleaned):
        return None
    normalized = _normalize_header_text(cleaned)
    if _contains_any(normalized, _DESCRIPTION_MARKERS + _QUANTITY_MARKERS + _AMOUNT_MARKERS):
        return None
    if _number_from_text(cleaned) is not None:
        return None
    if len(cleaned) < 8:
        return None
    return cleaned


def _prepend_description_context(item: LineItem, context: str) -> LineItem:
    description = str(item.get("description") or "").strip()
    if not description:
        return item
    updated = dict(item)
    updated["description"] = f"{context} {description}"
    return _ordered_line_item(updated)


def _english_line_item_from_text_line(line: str) -> LineItem | None:
    match = re.match(
        r"^\s*\d+[.)]\s+(?P<description>.+?)\s+"
        r"(?P<quantity>\d+(?:[,.]\d+)?)\s+"
        r"(?P<packages>\d+(?:[,.]\d+)?)\s+"
        r"(?P<unit_price>[0-9][0-9 .,'’]*)\s+"
        r"(?P<amount>[0-9][0-9 .,'’]*)\s*$",
        line,
    )
    if match is None:
        return None
    return _item_from_text_match(match, include_tva_rate=None)


def _latvian_line_item_from_text_line(line: str) -> LineItem | None:
    match = re.match(
        r"^\s*\d+\s+(?P<description>.+?)\s+\S+\s+"
        r"(?P<tva_rate>\d+(?:[,.]\d+)?)%\s+"
        r"(?P<quantity>[0-9][0-9 .,'’]*)\s+"
        r"(?P<unit_price>[0-9][0-9 .,'’]*)\s+"
        r"(?P<amount>[0-9][0-9 .,'’]*)\s*$",
        line,
    )
    if match is None:
        return _latvian_line_item_without_tax_from_text_line(
            line
        ) or _collapsed_service_line_item_from_text_line(line)
    return _item_from_text_match(match, include_tva_rate=_number_from_text(match.group("tva_rate")))


def _latvian_line_item_without_tax_from_text_line(line: str) -> LineItem | None:
    match = re.match(
        r"^\s*\d+\s+(?P<description>.+?)\s+\S+\.?\s+"
        r"(?P<quantity>[0-9][0-9 .,'’]*)\s+"
        r"(?P<unit_price>[0-9][0-9 .,'’]*)\s+"
        r"(?P<amount>[0-9][0-9 .,'’]*)\s*$",
        line,
    )
    if match is None:
        return None
    return _item_from_text_match(match, include_tva_rate=None)


def _collapsed_service_line_item_from_row(
    row: Sequence[object | None],
    *,
    fallback_tax_rate: float | None,
) -> LineItem | None:
    non_empty_cells = [_cell_text(cell) for cell in row if _cell_text(cell)]
    if len(non_empty_cells) != 1:
        return None
    return _collapsed_service_line_item_from_text_line(
        non_empty_cells[0],
        fallback_tax_rate=fallback_tax_rate,
    )


def _collapsed_service_line_item_from_text_line(
    line: str,
    *,
    fallback_tax_rate: float | None = None,
) -> LineItem | None:
    if _is_summary_label(line):
        return None
    match = re.match(
        r"^\s*(?P<description>.+?)\s+"
        r"(?P<unit_price>[0-9][0-9 .,'’]*)\s+"
        r"(?P<discount>\d+(?:[,.]\d+)?)%\s+"
        r"(?P<quantity>[0-9][0-9 .,'’]*)\s+"
        r"(?P<amount_ht>[0-9][0-9 .,'’]*)\s+"
        r"(?P<tax_amount>[0-9][0-9 .,'’]*)\s+"
        r"(?P<amount>[0-9][0-9 .,'’]*)\s*$",
        line,
    )
    if match is None:
        return None
    item = _item_from_text_match(match, include_tva_rate=fallback_tax_rate)
    if item is None:
        return None
    return item


def _item_from_text_match(
    match: re.Match[str],
    *,
    include_tva_rate: float | None,
) -> LineItem | None:
    amount = _number_from_text(match.group("amount"))
    if amount is None:
        return None
    item: LineItem = {
        "description": _clean_description(match.group("description")),
        "amount": amount,
    }
    quantity = _number_from_text(match.group("quantity"))
    unit_price = _number_from_text(match.group("unit_price"))
    if quantity is not None:
        item["quantity"] = quantity
    if unit_price is not None:
        item["unit_price"] = unit_price
    if include_tva_rate is not None:
        item["tva_rate"] = include_tva_rate
    return _ordered_line_item(item)


def _cell_text_at(row: Sequence[object | None], index: int) -> str:
    if index >= len(row):
        return ""
    return _cell_text(row[index])


def _number_at(row: Sequence[object | None], index: int | None) -> float | None:
    if index is None:
        return None
    return _number_from_text(_cell_text_at(row, index))


def _tax_rate_at(row: Sequence[object | None], index: int | None) -> float | None:
    if index is None:
        return None
    return _tax_rate_from_text(_cell_text_at(row, index))


def _tax_rate_from_text(text: str) -> float | None:
    match = re.search(r"(\d{1,2}(?:[,.]\d+)?)\s*%", text)
    if match is None:
        return None
    return _number_from_text(match.group(1))


def _cell_text(cell: object | None) -> str:
    if cell is None:
        return ""
    return _clean_description(str(cell))


def _clean_description(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _normalize_header_text(value: str) -> str:
    return _clean_description(value).casefold()


def _contains_any(value: str, markers: Sequence[str]) -> bool:
    return any(marker in value for marker in markers)


def _is_summary_label(value: str) -> bool:
    normalized = _normalize_header_text(value).strip(" :")
    return any(
        normalized == marker or normalized.startswith(f"{marker} ") for marker in _SUMMARY_MARKERS
    )


def _number_from_text(value: object | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    normalized = (
        text.replace("\u202f", "")
        .replace("\xa0", "")
        .replace(" ", "")
        .replace("€", "")
        .replace("EUR", "")
        .replace("eur", "")
        .replace("’", "")
        .replace("'", "")
    )
    if "," in normalized and "." in normalized:
        if normalized.rfind(",") > normalized.rfind("."):
            normalized = normalized.replace(".", "").replace(",", ".")
        else:
            normalized = normalized.replace(",", "")
    else:
        normalized = normalized.replace(",", ".")
    normalized = re.sub(r"[^0-9.+-]", "", normalized)
    if normalized in {"", "+", "-", ".", "+.", "-."}:
        return None
    try:
        return float(Decimal(normalized))
    except (InvalidOperation, ValueError):
        return None


def _ordered_line_item(item: Mapping[str, object]) -> LineItem:
    # 中文注释：保持字段输出顺序稳定，方便 confirmed_fields_json、
    # invoices.line_items_json 和 API 响应测试做精确断言。
    ordered: LineItem = {"description": item["description"]}
    for key in ("quantity", "unit_price", "amount", "tva_rate"):
        if key in item:
            ordered[key] = item[key]
    return ordered
