from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Final

EMPTY_VALUES: Final[tuple[object, ...]] = (None, "", [], {})
LINE_ITEMS_FIELD: Final[str] = "line_items"
TOTAL_FIELDS: Final[tuple[str, ...]] = (
    "amount_ht",
    "tva_amount",
    "amount_ttc",
    "discount_amount",
    "amount_discount",
)
CONFLICT_TRACKED_HEADER_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "supplier_name",
        "supplier_siren",
        "supplier_siret",
        "siret",
        "supplier_tva_no",
        "supplier_vat_no",
        "tva_no",
        "supplier_address",
        "buyer_name",
        "customer_name",
        "invoice_number",
        "invoice_date",
    }
)
PAGE_NUMBER_KEYS: Final[tuple[str, ...]] = ("page_number", "page", "page_index")


@dataclass(frozen=True, slots=True)
class MultipageMergeResult:
    raw_values: dict[str, object]
    evidence: dict[str, object]


@dataclass(slots=True)
class _HeaderCandidate:
    value: object
    pages: list[int]
    count: int = 0


def merge_pages(
    per_page_raw_values: Sequence[Mapping[str, object]],
    page_meta: object | None = None,
) -> dict[str, object]:
    return merge_pages_with_evidence(per_page_raw_values, page_meta).raw_values


def merge_pages_with_evidence(
    per_page_raw_values: Sequence[Mapping[str, object]],
    page_meta: object | None = None,
) -> MultipageMergeResult:
    pages = [dict(page) for page in per_page_raw_values]
    page_numbers = _page_numbers(page_meta, len(pages))
    conflicts: list[dict[str, object]] = []
    merged: dict[str, object] = {}

    # 跨页合并发生在 normalize 之前，只处理调用方已经显式给出的
    # page-level raw_values。这里不尝试从拼接文本、普通 list 字段或 OCR 备注反推页界，
    # 避免让确定性合并器变成隐式 parser，也避免引入新的 LLM/置信度策略。
    for field in _scalar_fields(pages):
        if field in TOTAL_FIELDS:
            continue
        value, conflict = _merge_scalar_field(
            field=field,
            pages=pages,
            page_numbers=page_numbers,
        )
        if value is not None:
            merged[field] = value
        if conflict is not None:
            conflicts.append(conflict)

    line_items = _merge_line_items(pages)
    if line_items:
        merged[LINE_ITEMS_FIELD] = line_items

    totals_source_page: dict[str, object] = {}
    for field in TOTAL_FIELDS:
        value, source_page = _merge_total_field(
            field=field,
            pages=pages,
            page_numbers=page_numbers,
        )
        if value is None:
            continue
        merged[field] = value
        totals_source_page[field] = source_page

    evidence: dict[str, object] = {
        "pages_processed": len(pages),
        "conflicts": conflicts,
        "totals_source_page": totals_source_page,
    }
    return MultipageMergeResult(raw_values=merged, evidence=evidence)


def _scalar_fields(pages: Sequence[Mapping[str, object]]) -> tuple[str, ...]:
    fields: list[str] = []
    for page in pages:
        for field in page:
            if field == LINE_ITEMS_FIELD or field in fields:
                continue
            fields.append(field)
    return tuple(fields)


def _merge_scalar_field(
    *,
    field: str,
    pages: Sequence[Mapping[str, object]],
    page_numbers: Sequence[int],
) -> tuple[object | None, dict[str, object] | None]:
    if field in CONFLICT_TRACKED_HEADER_FIELDS:
        return _merge_conflict_tracked_header(field, pages, page_numbers)
    return _first_non_empty_value(field, pages), None


def _merge_conflict_tracked_header(
    field: str,
    pages: Sequence[Mapping[str, object]],
    page_numbers: Sequence[int],
) -> tuple[object | None, dict[str, object] | None]:
    candidates: dict[str, _HeaderCandidate] = {}
    first_value: object | None = None

    for index, page in enumerate(pages):
        value = page.get(field)
        if _is_empty(value):
            continue
        if first_value is None:
            first_value = value
        normalized = _normalized_text_key(value)
        candidate = candidates.setdefault(
            normalized,
            _HeaderCandidate(value=value, pages=[]),
        )
        candidate.pages.append(page_numbers[index])
        candidate.count += 1

    if not candidates:
        return None, None
    if len(candidates) == 1:
        only_candidate = next(iter(candidates.values()))
        return only_candidate.value, None

    # PRD 任务同时要求“首页可信”和“冲突取出现最多”。这里把唯一多数
    # 作为更强证据；没有唯一多数时回落到首页非空/最早非空，确保规则确定且可审计。
    selected_value = _selected_conflict_value(candidates, first_value)
    conflict = {
        "reason": "multipage_conflict",
        "field": field,
        "selected_value": selected_value,
        "candidates": [
            {
                "value": candidate.value,
                "pages": candidate.pages,
                "count": candidate.count,
            }
            for candidate in candidates.values()
        ],
    }
    return selected_value, conflict


def _selected_conflict_value(
    candidates: Mapping[str, _HeaderCandidate],
    first_value: object | None,
) -> object:
    max_count = max(candidate.count for candidate in candidates.values())
    majority_candidates = [
        candidate for candidate in candidates.values() if candidate.count == max_count
    ]
    if len(majority_candidates) == 1:
        return majority_candidates[0].value
    if first_value is not None:
        return first_value
    return next(iter(candidates.values())).value


def _first_non_empty_value(
    field: str,
    pages: Sequence[Mapping[str, object]],
) -> object | None:
    # 非冲突字段只保留最早出现值，避免把备注、置信度等解释性字段
    # 的页间差异误报为业务冲突；真正影响金额/法定要素的字段由专门规则处理。
    for page in pages:
        value = page.get(field)
        if not _is_empty(value):
            return value
    return None


def _merge_line_items(pages: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    merged: list[dict[str, object]] = []
    seen_keys: set[tuple[str, str, str, str]] = set()
    for page in pages:
        line_items = page.get(LINE_ITEMS_FIELD)
        if not isinstance(line_items, Sequence) or isinstance(line_items, (str, bytes)):
            continue
        for item in line_items:
            if not isinstance(item, Mapping):
                continue
            normalized_item = dict(item)
            item_key = _line_item_key(normalized_item)
            if item_key in seen_keys:
                continue
            seen_keys.add(item_key)
            merged.append(normalized_item)
    return merged


def _line_item_key(item: Mapping[str, object]) -> tuple[str, str, str, str]:
    description = " ".join(str(item.get("description") or "").strip().lower().split())
    quantity = _decimal_key(item.get("quantity"))
    unit_price = _decimal_key(item.get("unit_price"))
    ht_amount = _decimal_key(item.get("amount_ht"))
    if not ht_amount:
        ht_amount = _decimal_key(item.get("amount"))
    return (description, quantity, unit_price, ht_amount)


def _merge_total_field(
    *,
    field: str,
    pages: Sequence[Mapping[str, object]],
    page_numbers: Sequence[int],
) -> tuple[object | None, object | None]:
    if not pages:
        return None, None

    last_page_value = pages[-1].get(field)
    if not _is_empty(last_page_value):
        return last_page_value, page_numbers[-1]

    total = Decimal("0")
    found = False
    for page in pages:
        decimal_value = _to_decimal(page.get(field))
        if decimal_value is None:
            continue
        total += decimal_value
        found = True
    if not found:
        return None, None
    return _format_decimal(total), "fallback_sum"


def _page_numbers(page_meta: object | None, count: int) -> tuple[int, ...]:
    page_meta_items = _page_meta_items(page_meta)
    numbers: list[int] = []
    for index in range(count):
        page_number = None
        if index < len(page_meta_items):
            page_number = _page_number_from_meta(page_meta_items[index])
        numbers.append(page_number if page_number is not None else index + 1)
    return tuple(numbers)


def _page_meta_items(page_meta: object | None) -> list[Mapping[str, object]]:
    if isinstance(page_meta, Mapping):
        pages = page_meta.get("pages")
        if isinstance(pages, Sequence) and not isinstance(pages, (str, bytes)):
            return [item for item in pages if isinstance(item, Mapping)]
        return [page_meta]
    if isinstance(page_meta, Sequence) and not isinstance(page_meta, (str, bytes)):
        return [item for item in page_meta if isinstance(item, Mapping)]
    return []


def _page_number_from_meta(page_meta: Mapping[str, object]) -> int | None:
    for key in PAGE_NUMBER_KEYS:
        value = page_meta.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value + 1 if key == "page_index" else value
        if isinstance(value, str) and value.strip().isdigit():
            number = int(value.strip())
            return number + 1 if key == "page_index" else number
    return None


def _is_empty(value: object) -> bool:
    return value in EMPTY_VALUES


def _normalized_text_key(value: object) -> str:
    return " ".join(str(value).strip().lower().split())


def _decimal_key(value: object) -> str:
    decimal_value = _to_decimal(value)
    if decimal_value is None:
        return "" if _is_empty(value) else _normalized_text_key(value)
    return format(decimal_value.normalize(), "f")


def _to_decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    normalized = str(value).strip()
    if not normalized:
        return None
    normalized = (
        normalized.replace("\u202f", "")
        .replace("\xa0", "")
        .replace(" ", "")
        .replace("€", "")
        .replace("EUR", "")
        .replace("eur", "")
        .replace("’", "")
        .replace("'", "")
        .replace(",", ".")
    )
    try:
        return Decimal(normalized)
    except (InvalidOperation, ValueError):
        return None


def _format_decimal(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")), "f")


__all__ = [
    "MultipageMergeResult",
    "merge_pages",
    "merge_pages_with_evidence",
]
