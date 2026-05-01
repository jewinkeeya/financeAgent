from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import cast

from keeya_skills.context import SkillContext
from keeya_skills.ingestion.invoice_european_text_parser import (
    extract_european_invoice_text_values,
)
from keeya_skills.ingestion.invoice_line_item_parser import (
    extract_invoice_line_items_from_sources,
)
from keeya_skills.ingestion.invoice_multipage_merger import (
    MultipageMergeResult,
    merge_pages_with_evidence,
)

NON_FORMAL_DOCUMENT_KINDS = {"devis", "bon_de_commande"}
TEXT_SOURCE_KEYS = ("ocr_text", "ocr_raw_text", "text_content", "document_text")
GENERIC_SUPPLIER_LABELS = {
    "seller",
    "vendor",
    "supplier",
    "customer",
    "buyer",
    "bill to",
    "ship to",
    "legal address",
    "registered address",
    "invoice",
    "facture",
}
MAPPING_SOURCE_KEYS = (
    "ocr_result",
    "ocr_payload",
    "parsed_document",
    "structured_output",
    "extracted_fields",
)
INVOICE_VALUE_KEYS = (
    "supplier_name",
    "supplier_siren",
    # 中文注释：TVA 号是 PRD08 invoice legal element 的 checker 输入。
    # provider/schema/checker 三层必须都保留同名字段，否则完整 OCR 候选会在
    # service 归一化边界被丢弃，并被误判为人工确认 WARN。
    "supplier_tva_no",
    "supplier_address",
    "invoice_number",
    "invoice_date",
    "due_date",
    "amount_ht",
    "tva_rate",
    "tva_amount",
    "amount_ttc",
    "currency",
    "document_kind",
    "category_id",
    "line_items",
    "parsing_confidence",
    "parsing_notes",
)
MULTIPAGE_RAW_VALUE_KEYS = ("per_page_raw_values", "page_raw_values", "raw_values_by_page")
PAGE_META_KEYS = ("page_meta", "page_metadata")
TABLE_SOURCE_KEYS = ("ocr_tables", "pdf_tables", "extracted_tables")
AMOUNT_HT_LABELS = (
    "amount ht",
    "montant ht",
    "total ht",
    "subtotal",
    "sous-total",
    "cena bez pvn",
    "summa bez pvn",
    "net amount",
    "ht",
)
AMOUNT_TTC_TEXT_LABELS = (
    "total amount invoice",
    "total amount",
    "amount due",
    "amount payable",
    "grand total",
    "total ttc",
    "montant ttc",
    "kopējā summa",
    "kopeja summa",
    "summa apmaksai",
    "cena ar pvn",
    "apmaksai",
    "ttc",
    "total",
)
AMOUNT_TTC_TABLE_LABELS = (
    "total amount invoice",
    "total amount",
    "amount due",
    "amount payable",
    "grand total",
    "total ttc",
    "montant ttc",
    "kopējā summa",
    "kopeja summa",
    "summa apmaksai",
    "cena ar pvn",
    "apmaksai",
    "total:",
)


@dataclass(frozen=True, slots=True)
class _RawInvoiceValuesResult:
    raw_values: dict[str, object]
    multipage_evidence: dict[str, object] | None


def _build_invoice_value_skeleton(
    values: Mapping[str, object] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "supplier_name": None,
        "supplier_siren": None,
        "supplier_tva_no": None,
        "supplier_address": None,
        "invoice_number": None,
        "invoice_date": None,
        "due_date": None,
        "amount_ht": None,
        "tva_rate": None,
        "tva_amount": None,
        "amount_ttc": None,
        "currency": None,
        "document_kind": None,
        "category_id": None,
        "line_items": [],
        "parsing_confidence": None,
        "parsing_notes": None,
    }
    if values is not None:
        payload.update(values)
    return payload


def _mapping_arg(arguments: Mapping[str, object], key: str) -> Mapping[str, object] | None:
    value = arguments.get(key)
    if isinstance(value, Mapping):
        return value
    return None


def _has_material_invoice_value(values: Mapping[str, object]) -> bool:
    for value in values.values():
        if value not in (None, "", [], {}):
            return True
    return False


def _string_list(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [str(item) for item in value if str(item)]


def _string_arg(arguments: Mapping[str, object], key: str) -> str | None:
    value = arguments.get(key)
    if value is None:
        return None
    string_value = str(value).strip()
    return string_value or None


def _build_raw_invoice_values(arguments: Mapping[str, object]) -> dict[str, object]:
    return _build_raw_invoice_values_with_evidence(arguments).raw_values


def _build_raw_invoice_values_with_evidence(
    arguments: Mapping[str, object],
) -> _RawInvoiceValuesResult:
    raw_values = _build_invoice_value_skeleton()
    multipage_evidence: dict[str, object] | None = None

    for source in _invoice_mapping_sources(arguments):
        evidence = _merge_invoice_values(raw_values, _with_multipage_context(source, arguments))
        if evidence is not None:
            multipage_evidence = evidence

    evidence = _merge_invoice_values(raw_values, arguments)
    if evidence is not None:
        multipage_evidence = evidence
    _backfill_raw_values(raw_values, _extract_invoice_values_from_text(arguments))

    raw_value_overrides = _mapping_arg(arguments, "raw_values")
    if raw_value_overrides is not None:
        evidence = _merge_invoice_values(
            raw_values,
            _with_multipage_context(raw_value_overrides, arguments),
        )
        if evidence is not None:
            multipage_evidence = evidence

    return _RawInvoiceValuesResult(
        raw_values=raw_values,
        multipage_evidence=multipage_evidence,
    )


def _invoice_mapping_sources(arguments: Mapping[str, object]) -> list[Mapping[str, object]]:
    sources: list[Mapping[str, object]] = []
    for key in MAPPING_SOURCE_KEYS:
        value = arguments.get(key)
        if isinstance(value, Mapping):
            sources.append(value)
    return sources


def _merge_invoice_values(
    destination: dict[str, object],
    source: Mapping[str, object],
) -> dict[str, object] | None:
    multipage_result = _merge_multipage_invoice_values(destination, source)
    if multipage_result is not None:
        return multipage_result.evidence

    nested_raw_values = source.get("raw_values")
    if isinstance(nested_raw_values, Mapping):
        nested_evidence = _merge_invoice_values(destination, nested_raw_values)
    else:
        nested_evidence = None

    _merge_flat_invoice_values(destination, source)
    return nested_evidence


def _merge_flat_invoice_values(
    destination: dict[str, object],
    source: Mapping[str, object],
) -> None:
    for key in INVOICE_VALUE_KEYS:
        if key not in source:
            continue
        if key == "line_items":
            line_items = _line_items_value(source.get("line_items"))
            if line_items:
                destination["line_items"] = line_items
            continue
        destination[key] = source[key]
    if "ocr_confidence" in source:
        # 中文注释：`ocr_confidence` 是 `parsing_confidence` 的标准化展示别名，
        # 不放进基础 skeleton，避免空 OCR 结果多出新字段；但若调用方显式传入，
        # 仍要纳入 raw 候选，随后统一归一为数值。
        destination["ocr_confidence"] = source["ocr_confidence"]

    # 中文注释：Gemini structured output 常见字段名是 document_type。
    # 这里只把它映射进现有 document_kind 候选字段，不新增输出契约，也不影响
    # 后续 normalization/checker 对非正式凭证的判定。
    document_type = source.get("document_type")
    if (
        "document_kind" not in source
        and destination.get("document_kind") in (None, [], {})
        and document_type not in (None, "", [], {})
    ):
        destination["document_kind"] = document_type


def _merge_multipage_invoice_values(
    destination: dict[str, object],
    source: Mapping[str, object],
) -> MultipageMergeResult | None:
    if _pdf_page_count(source) <= 1:
        return None

    per_page_raw_values = _per_page_raw_values(source)
    if not per_page_raw_values:
        return None

    # 中文注释：多页路径必须同时满足 `pdf_page_count > 1` 和显式 page-level
    # raw_values。这里只把合并后的字段写回既有 skeleton；evidence 走返回值旁路，
    # 防止 `multipage_evidence` 临时信息泄漏进 raw/normalized/confirmed 三层值 schema。
    result = merge_pages_with_evidence(per_page_raw_values, _page_meta(source))
    _merge_flat_invoice_values(destination, result.raw_values)
    return result


def _with_multipage_context(
    source: Mapping[str, object],
    arguments: Mapping[str, object],
) -> Mapping[str, object]:
    if _pdf_page_count(source) > 1:
        return source
    context: dict[str, object] = {}
    for key in (*PAGE_META_KEYS, "preprocessing_metadata", "ocr_preprocessing"):
        if key in arguments and key not in source:
            context[key] = arguments[key]
    if not context:
        return source
    return {**source, **context}


def _pdf_page_count(source: Mapping[str, object]) -> int:
    for candidate in _metadata_candidates(source):
        value = candidate.get("pdf_page_count")
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
    return 1


def _metadata_candidates(source: Mapping[str, object]) -> tuple[Mapping[str, object], ...]:
    candidates: list[Mapping[str, object]] = [source]
    for key in ("preprocessing_metadata", "ocr_preprocessing", "metadata"):
        value = source.get(key)
        if isinstance(value, Mapping):
            candidates.append(value)
    return tuple(candidates)


def _per_page_raw_values(source: Mapping[str, object]) -> list[Mapping[str, object]]:
    for key in MULTIPAGE_RAW_VALUE_KEYS:
        page_values = _coerce_page_raw_values(source.get(key))
        if page_values:
            return page_values

    page_values = _coerce_page_raw_values(source.get("raw_values"))
    if page_values:
        return page_values

    pages = source.get("pages")
    if isinstance(pages, Sequence) and not isinstance(pages, (str, bytes)):
        nested_pages: list[Mapping[str, object]] = []
        for page in pages:
            if not isinstance(page, Mapping):
                continue
            raw_values = page.get("raw_values")
            if isinstance(raw_values, Mapping):
                nested_pages.append(raw_values)
        if nested_pages:
            return nested_pages
    return []


def _coerce_page_raw_values(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _page_meta(source: Mapping[str, object]) -> object | None:
    for key in PAGE_META_KEYS:
        if key in source:
            return source[key]
    pages = source.get("pages")
    if isinstance(pages, Sequence) and not isinstance(pages, (str, bytes)):
        return [page for page in pages if isinstance(page, Mapping)]
    return None


def _backfill_raw_values(
    raw_values: dict[str, object],
    source: Mapping[str, object],
) -> None:
    for key, value in source.items():
        if key not in raw_values:
            continue
        current_value = raw_values[key]
        if current_value not in (None, [], {}):
            continue
        if value in (None, [], {}):
            continue
        raw_values[key] = value


def _extract_invoice_values_from_text(arguments: Mapping[str, object]) -> dict[str, object]:
    text = _ocr_text(arguments)
    if text is None:
        return {}

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return {}

    # 中文注释：拉脱维亚/波罗的海电信和服务发票会在文本层标签中暴露稳定法定字段，
    # 例如 `Rēķina Nr.`、`PVN reģ. nr.`、`Kopā apmaksai`。通用法英解析器无法区分
    # 这些字段和买方标签，因此先读取这些确定性候选，再回退到既有通用规则。
    european_values = extract_european_invoice_text_values(
        text,
        tables=_table_payloads(arguments),
    )
    supplier_name = european_values.get("supplier_name")
    if supplier_name is None and not _should_skip_generic_supplier_fallback(text, european_values):
        supplier_name = _extract_supplier_name(lines)
    document_kind = european_values.get("document_kind") or _extract_document_kind(text)
    currency = european_values.get("currency") or _extract_currency(text)
    amount_ht = european_values.get("amount_ht") or _extract_labeled_amount(text, AMOUNT_HT_LABELS)
    tva_rate = european_values.get("tva_rate") or _extract_tva_rate(text)
    tva_amount = european_values.get("tva_amount") or _extract_tva_amount(text)
    amount_ttc = european_values.get("amount_ttc") or _extract_labeled_amount(
        text, AMOUNT_TTC_TEXT_LABELS
    )
    line_items = extract_invoice_line_items_from_sources(arguments, text=text)
    if amount_ttc is None:
        amount_ttc = _extract_labeled_amount_from_tables(arguments, AMOUNT_TTC_TABLE_LABELS)
    if amount_ttc is None:
        amount_ttc = _infer_amount_ttc_from_line_items_when_gross_label_present(
            arguments,
            line_items,
        )
    if amount_ht is None:
        amount_ht = _infer_amount_ht_from_zero_tax_total(
            amount_ttc=amount_ttc,
            tva_rate=tva_rate,
            tva_amount=tva_amount,
        )

    extracted: dict[str, object] = {
        "supplier_name": supplier_name,
        "supplier_siren": european_values.get("supplier_siren"),
        "supplier_tva_no": european_values.get("supplier_tva_no"),
        "supplier_address": european_values.get("supplier_address"),
        "invoice_number": european_values.get("invoice_number") or _extract_invoice_number(text),
        "invoice_date": european_values.get("invoice_date") or _extract_invoice_date(text),
        "due_date": european_values.get("due_date"),
        "amount_ht": amount_ht,
        "tva_rate": tva_rate,
        "tva_amount": tva_amount,
        "amount_ttc": amount_ttc,
        "currency": currency,
        "document_kind": document_kind,
        "parsing_notes": "deterministic_ocr_text_parse",
    }
    deterministic_confidence = _deterministic_text_parse_confidence(extracted)
    if deterministic_confidence is not None:
        # 中文注释：电子 PDF 文本层解析没有外部 provider 的原始置信度字段，
        # 但这是 OCR skill 内部的确定性解析分支。核心日期、金额和币种都来自同一
        # 文本层并已命中时，给出高置信解释信号，供下游 `ocr_confidence` 展示；
        # 该信号不参与 checker 放行，也不把凭证变成正式分类结果。
        extracted["parsing_confidence"] = deterministic_confidence
    if line_items:
        # 中文注释：电子 PDF 的表格行项目来自同一次 OCR/text-layer 输入，
        # 仍然只写入 raw/normalized 候选值。后续必须经过 checker PASS promotion
        # 或人工确认，才会投影到 `invoices.line_items_json`。
        extracted["line_items"] = line_items
    return {key: value for key, value in extracted.items() if value is not None}


def _deterministic_text_parse_confidence(values: Mapping[str, object]) -> str | None:
    # 中文注释：只在电子文本层核心字段完整时补 confidence。缺少日期、金额或币种
    # 的解析仍保持空值，避免把“部分抽取成功”误表达成高置信 OCR。
    required_keys = ("invoice_date", "amount_ttc", "currency")
    if all(values.get(key) not in (None, "", [], {}) for key in required_keys):
        return "high"
    return None


def _ocr_text(arguments: Mapping[str, object]) -> str | None:
    for key in TEXT_SOURCE_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return value

    ocr_lines = arguments.get("ocr_lines")
    if isinstance(ocr_lines, Sequence) and not isinstance(ocr_lines, (str, bytes)):
        joined_lines = "\n".join(str(item).strip() for item in ocr_lines if str(item).strip())
        return joined_lines or None

    return None


def _should_skip_generic_supplier_fallback(
    text: str,
    european_values: Mapping[str, object],
) -> bool:
    if european_values.get("supplier_name") is not None:
        return False
    # 中文注释：拉脱维亚模板发票可能保留发票号/日期，但把供应商区块整体遮白。
    # 这时旧的“第一条非空行”兜底会把文档标题或服务行误当 supplier_name；
    # 对凭证候选来说，返回 null 比写入虚假主体更安全。
    lowered = text.lower()
    return any(
        marker in lowered for marker in ("faktūrrēķins", "fakturrekins", "rēķins nr", "rekins nr")
    )


def _extract_supplier_name(lines: Sequence[str]) -> str | None:
    for line in lines:
        lowered = line.lower()
        if re.search(r"\b\d{4}\.\s*gada\b", lowered):
            continue
        if any(
            marker in lowered
            for marker in (
                "facture",
                "faktūrrēķins",
                "fakturrēķins",
                "fakturrekins",
                "invoice",
                "rēķins",
                "rekins",
                "rēķina",
                "rekina",
                "date",
                "ht",
                "ttc",
                "tva",
                "vat",
                "pvn",
                "reģ. nr",
                "reg. nr",
                "piegādātājs",
                "piegadatajs",
                "saņēmējs",
                "sanemejs",
                "adrese",
                "norēķinu",
                "n/konts",
                "pakalpojumu",
                "pakalpojumu sniegšanas vieta",
                "apmaksas datums",
                "samaksas veids",
                "darījumu vieta",
                "pakalpojuma sniegšanas periods",
                "vārdiem",
                "vārdiem:",
                "rēķins sagatavots",
            )
        ):
            continue
        if _looks_like_amount_or_tax_summary_line(line):
            continue
        if lowered.strip(" :：.-") in GENERIC_SUPPLIER_LABELS:
            continue
        return line.strip()
    # 中文注释：文本层中只出现 SELLER/CUSTOMER 等区块标题时不能伪造成供应商名。
    # supplier_name 已可空，宁可返回 None，也不把版式标签写入候选字段。
    return None


def _looks_like_amount_or_tax_summary_line(line: str) -> bool:
    # 中文注释：电子 PDF 文本层常把税率行、Total 行拆成普通文本行。
    # supplier_name 是可空候选，不能把 `PVN 0% 0,00`、`Total 820,00`
    # 这类金额摘要误当供应商名，否则后续审批证据会显示虚假的主体。
    return re.search(r"\d", line) is not None and (
        re.search(r"\b(?:eur|usd|gbp|chf)\b|€|%", line, flags=re.IGNORECASE) is not None
        or re.search(
            r"\b(?:total|amount|montant|subtotal|sous-total|ht|ttc|tva|vat|pvn)\b",
            line,
            flags=re.IGNORECASE,
        )
        is not None
    )


def _extract_document_kind(text: str) -> str | None:
    lowered = text.lower()
    if "bon de commande" in lowered:
        return "bon_de_commande"
    if "devis" in lowered:
        return "devis"
    if "facture" in lowered:
        return "facture"
    if "invoice" in lowered:
        return "invoice"
    return None


def _extract_invoice_number(text: str) -> str | None:
    patterns = (
        r"(?:r[ēe]ķin(?:s|a)\s*(?:nr\.?|numurs)?)\s*[:#.]?\s*([A-Z0-9/_-]+)",
        r"(?:invoice\s*(?:no|number)|facture\s*n[o°]|num[eé]ro)\s*[:#]?\s*([A-Z0-9/_-]+)",
        r"(?:facture|invoice)\s*(?:n[o°]?\.?|nr\.?|number|num[eé]ro)\s*[:#.]?\s*([A-Z0-9][A-Z0-9/_-]+)",
        r"(?:facture|invoice)\s+([A-Z0-9][A-Z0-9/_-]+)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match is not None:
            invoice_number = match.group(1).strip()
            if invoice_number.lower().strip(".") in {"n", "no", "nr", "number"}:
                continue
            return invoice_number
    return None


def _extract_invoice_date(text: str) -> str | None:
    patterns = (
        r"(?:date|invoice date|date de facture)\D{0,8}(\d{2}[./-]\d{2}[./-]\d{4})",
        r"(?:date|invoice date|date de facture)\D{0,8}(\d{4}[./-]\d{2}[./-]\d{2})",
        r"(\d{2}[./-]\d{2}[./-]\d{4})",
        r"(\d{4}[./-]\d{2}[./-]\d{2})",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match is not None:
            return match.group(1).strip()
    return None


def _extract_labeled_amount(text: str, labels: Sequence[str]) -> str | None:
    label_pattern = "|".join(re.escape(label) for label in sorted(labels, key=len, reverse=True))
    match = re.search(
        rf"(?:{label_pattern})[^\d]{{0,16}}([0-9][0-9 .,'’]*)",
        text,
        flags=re.IGNORECASE,
    )
    if match is None:
        return None
    amount_text = match.group(1).strip().replace("’", "")
    return amount_text or None


def _extract_labeled_amount_from_tables(
    arguments: Mapping[str, object],
    labels: Sequence[str],
) -> str | None:
    # 中文注释：部分电子 PDF 的 text layer 会丢掉总额行附近的换行关系，
    # 但 pdfplumber/上游 OCR 仍会给出表格单元格。这里只在同一表格行存在
    # 明确“含税/应付总额”标签时读取右侧金额，避免把商品小计误当 TTC。
    for table in _table_payloads(arguments):
        for row in table:
            cells = [_cell_text(cell) for cell in row]
            for index, cell in enumerate(cells):
                if not _contains_label_marker(cell, labels):
                    continue
                amount_text = _last_amount_text(cells[index + 1 :])
                if amount_text is None:
                    amount_text = _amount_text_after_label(cell, labels)
                if amount_text is not None:
                    return amount_text
    return None


def _infer_amount_ttc_from_line_items_when_gross_label_present(
    arguments: Mapping[str, object],
    line_items: Sequence[Mapping[str, object]],
) -> str | None:
    if len(line_items) != 1 or not _has_gross_total_label(arguments):
        return None

    # 中文注释：只处理“单条服务行 + 表头/总额区域明确写着 CENA ar PVN /
    # Kopējā summa / Total TTC”的确定性场景。多行明细不在这里求和，避免在
    # 单价、税前金额和含税金额混杂的欧洲发票上编造 amount_ttc。
    amount = _decimal_from_amount_text(line_items[0].get("amount"))
    if amount is None or amount <= Decimal("0"):
        return None
    return _format_decimal_amount(amount)


def _has_gross_total_label(arguments: Mapping[str, object]) -> bool:
    text = _ocr_text(arguments)
    if text is not None and _contains_label_marker(text, AMOUNT_TTC_TABLE_LABELS):
        return True
    return any(
        _contains_label_marker(_cell_text(cell), AMOUNT_TTC_TABLE_LABELS)
        for table in _table_payloads(arguments)
        for row in table
        for cell in row
    )


def _table_payloads(arguments: Mapping[str, object]) -> list[list[list[object | None]]]:
    tables: list[list[list[object | None]]] = []
    for key in TABLE_SOURCE_KEYS:
        tables.extend(_coerce_table_payload(arguments.get(key)))
    return tables


def _coerce_table_payload(value: object) -> list[list[list[object | None]]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    if _looks_like_table(value):
        return [_normalize_table(value)]

    tables: list[list[list[object | None]]] = []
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


def _normalize_table(value: Sequence[object]) -> list[list[object | None]]:
    table: list[list[object | None]] = []
    for row in value:
        if not isinstance(row, Sequence) or isinstance(row, (str, bytes)):
            continue
        table.append([cell if cell is None or isinstance(cell, str) else str(cell) for cell in row])
    return table


def _cell_text(cell: object | None) -> str:
    if cell is None:
        return ""
    return re.sub(r"\s+", " ", str(cell)).strip()


def _contains_label_marker(value: str, labels: Sequence[str]) -> bool:
    normalized = _normalize_label_text(value)
    return any(_normalize_label_text(label) in normalized for label in labels)


def _normalize_label_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip(" :：.-").casefold()


def _last_amount_text(values: Sequence[str]) -> str | None:
    for value in reversed(values):
        matches = [
            match.group(0).strip().replace("’", "")
            for match in re.finditer(r"[-+]?[0-9][0-9 .,'’]*", value)
            if _decimal_from_amount_text(match.group(0)) is not None
        ]
        if matches:
            return matches[-1]
    return None


def _amount_text_after_label(value: str, labels: Sequence[str]) -> str | None:
    normalized_value = _normalize_label_text(value)
    for label in sorted(labels, key=len, reverse=True):
        normalized_label = _normalize_label_text(label)
        label_index = normalized_value.find(normalized_label)
        if label_index < 0:
            continue
        tail = value[label_index + len(label) :]
        amount_text = _last_amount_text((tail,))
        if amount_text is not None:
            return amount_text
    return None


def _extract_tva_rate(text: str) -> str | None:
    match = re.search(
        r"\b(?:tva|vat|pvn)\b\s*([0-9]{1,2}(?:[.,][0-9]+)?)\s*%",
        text,
        flags=re.IGNORECASE,
    )
    if match is None:
        return None
    return match.group(1).strip()


def _extract_tva_amount(text: str) -> str | None:
    # 中文注释：TVA/VAT 附近的数字不一定是税额；很多英文发票会出现
    # `VAT Reg. No.` / `VAT number` 这类供应商识别号。这里按行提取并先过滤
    # 注册号行，避免把长编号当作 `tva_amount` 候选值交给财务确认。
    patterns = (
        r"\b(?:tva|vat|pvn)\b\s*[0-9]{1,2}(?:[.,][0-9]+)?\s*%\s*[:：]?\s*"
        r"([0-9][0-9 .,'’]*)",
        r"\b(?:tva|vat|pvn)\b\s*(?:amount|montant|summa|tax)\b[^\d]{0,16}"
        r"([0-9][0-9 .,'’]*)",
    )
    for line in text.splitlines():
        if _looks_like_vat_identifier_line(line):
            continue
        for pattern in patterns:
            match = re.search(pattern, line, flags=re.IGNORECASE)
            if match is not None:
                amount_text = match.group(1).strip().replace("’", "")
                return amount_text or None
    return None


def _looks_like_vat_identifier_line(line: str) -> bool:
    lowered = line.lower()
    if "vat" not in lowered and "tva" not in lowered and "pvn" not in lowered:
        return False
    # 中文注释：这些词通常描述税号/注册号，而不是金额；一旦同一行同时包含
    # VAT/TVA 与编号语义，就把该行排除在税额候选解析之外。
    return (
        re.search(
            r"\b(?:vat|tva|pvn)\b[^\n]{0,32}"
            r"\b(?:reg|registration|reģ|nr|no|number|id|identifier)\b",
            lowered,
        )
        is not None
    )


def _infer_amount_ht_from_zero_tax_total(
    *,
    amount_ttc: str | None,
    tva_rate: str | None,
    tva_amount: str | None,
) -> str | None:
    # 中文注释：当文本层明确给出 0% 税率和 0,00 税额时，HT 等于 TTC 是确定性
    # 金额三角，不是模型猜测。其它税率或缺税额场景保持空值，让 checker/人工确认收口。
    total_amount = _decimal_from_amount_text(amount_ttc)
    tax_rate = _decimal_from_amount_text(tva_rate)
    tax_amount = _decimal_from_amount_text(tva_amount)
    if total_amount is None or tax_rate is None or tax_amount is None:
        return None
    if tax_rate != Decimal("0") or tax_amount != Decimal("0"):
        return None
    if total_amount < Decimal("0"):
        return None
    return _format_decimal_amount(total_amount - tax_amount)


def _decimal_from_amount_text(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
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
        .replace(",", ".")
    )
    try:
        return Decimal(normalized)
    except (InvalidOperation, ValueError):
        return None


def _format_decimal_amount(value: Decimal) -> str:
    return str(value.quantize(Decimal("0.01")))


def _extract_currency(text: str) -> str | None:
    if "€" in text:
        return "EUR"
    match = re.search(r"\b(EUR|USD|GBP|CHF)\b", text, flags=re.IGNORECASE)
    if match is None:
        return None
    return match.group(1).upper()


def _normalize_invoice_values(raw_values: Mapping[str, object]) -> dict[str, object]:
    normalized_values = dict(raw_values)
    normalized_values["supplier_name"] = _normalize_text(raw_values.get("supplier_name"))
    normalized_values["supplier_siren"] = _normalize_text(raw_values.get("supplier_siren"))
    normalized_values["supplier_tva_no"] = _normalize_text(raw_values.get("supplier_tva_no"))
    normalized_values["supplier_address"] = _normalize_text(raw_values.get("supplier_address"))
    normalized_values["invoice_number"] = _normalize_text(raw_values.get("invoice_number"))
    normalized_values["invoice_date"] = _normalize_date(raw_values.get("invoice_date"))
    normalized_values["due_date"] = _normalize_date(raw_values.get("due_date"))
    normalized_values["amount_ht"] = _normalize_amount(raw_values.get("amount_ht"))
    normalized_values["tva_rate"] = _normalize_amount(raw_values.get("tva_rate"))
    normalized_values["tva_amount"] = _normalize_amount(raw_values.get("tva_amount"))
    normalized_values["amount_ttc"] = _normalize_amount(raw_values.get("amount_ttc"))
    normalized_values["currency"] = _normalize_currency(raw_values.get("currency"))
    normalized_values["document_kind"] = _normalize_document_kind(raw_values.get("document_kind"))
    normalized_values["category_id"] = _normalize_text(raw_values.get("category_id"))
    normalized_values["line_items"] = _normalize_line_items(raw_values.get("line_items"))
    normalized_values["parsing_notes"] = _normalize_text(raw_values.get("parsing_notes"))
    parsing_confidence = _normalize_text(raw_values.get("parsing_confidence"))
    if parsing_confidence is None:
        parsing_confidence = _deterministic_structured_parse_confidence(normalized_values)
    normalized_values["parsing_confidence"] = parsing_confidence
    confidence_values = dict(raw_values)
    confidence_values["parsing_confidence"] = parsing_confidence
    ocr_confidence = _normalize_ocr_confidence(confidence_values)
    if ocr_confidence is not None:
        # 中文注释：PRD08 规定 provider 原始字段名是 `parsing_confidence`，
        # `ocr_confidence` 只是下游展示/筛选别名。这里在 normalized 候选边界生成
        # 数值别名，后续 confirmed promotion 和 invoices 投影才能写入 float 列；
        # 该值不参与 checker PASS/WARN/FAIL 判定，也不能替代人工确认。
        normalized_values["ocr_confidence"] = ocr_confidence
    return normalized_values


def _deterministic_structured_parse_confidence(values: Mapping[str, object]) -> str | None:
    # 中文注释：Excel / PDF 文本层这类 deterministic parser 没有外部模型置信度，
    # 但它们能从结构化单元格或文本层稳定取得日期、金额、币种三件核心字段。
    # 只有在解析来源明确且核心字段完整时才补 high，避免把部分抽取误包装成高置信。
    if values.get("parsing_notes") not in {
        "deterministic_ocr_text_parse",
        "deterministic_xlsx_parse",
    }:
        return None
    required_values = (
        values.get("invoice_date"),
        values.get("amount_ttc"),
        values.get("currency"),
    )
    if all(value not in (None, "", [], {}) for value in required_values):
        return "high"
    return None


def _normalize_invoice_value_overrides(values: Mapping[str, object]) -> dict[str, object]:
    normalized_values: dict[str, object] = {}
    for key, value in values.items():
        if key in {
            "supplier_name",
            "supplier_siren",
            "supplier_tva_no",
            "supplier_address",
            "invoice_number",
            "category_id",
            "parsing_confidence",
            "parsing_notes",
        }:
            normalized_values[key] = _normalize_text(value)
        elif key in {"invoice_date", "due_date"}:
            normalized_values[key] = _normalize_date(value)
        elif key in {"amount_ht", "tva_rate", "tva_amount", "amount_ttc"}:
            normalized_values[key] = _normalize_amount(value)
        elif key == "currency":
            normalized_values[key] = _normalize_currency(value)
        elif key == "document_kind":
            normalized_values[key] = _normalize_document_kind(value)
        elif key == "line_items":
            normalized_values[key] = _normalize_line_items(value)
        elif key == "ocr_confidence":
            confidence = _normalize_numeric_confidence(value)
            if confidence is not None:
                normalized_values[key] = confidence
        else:
            normalized_values[key] = value
    if "ocr_confidence" not in normalized_values:
        confidence = _confidence_label_to_score(
            _normalize_text(normalized_values.get("parsing_confidence"))
        )
        if confidence is not None:
            # 中文注释：人工确认或测试替身可能只传 PRD08 的原始别名
            # `parsing_confidence`。这里仅在能确定映射时补 `ocr_confidence`，
            # 未知文本保持缺省，避免伪造模型置信度。
            normalized_values["ocr_confidence"] = confidence
    return normalized_values


def _normalize_ocr_confidence(values: Mapping[str, object]) -> float | None:
    explicit_confidence = _normalize_numeric_confidence(values.get("ocr_confidence"))
    if explicit_confidence is not None:
        return explicit_confidence
    explicit_label_confidence = _confidence_label_to_score(
        _normalize_text(values.get("ocr_confidence"))
    )
    if explicit_label_confidence is not None:
        return explicit_label_confidence
    return _confidence_label_to_score(_normalize_text(values.get("parsing_confidence")))


def _normalize_numeric_confidence(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        confidence = float(str(value).strip())
    except ValueError:
        return None
    if confidence < 0 or confidence > 1:
        return None
    return round(confidence, 4)


def _confidence_label_to_score(value: str | None) -> float | None:
    if value is None:
        return None
    normalized_tokens = set(re.findall(r"[a-z]+", value.casefold()))
    if "high" in normalized_tokens:
        return 0.95
    if "medium" in normalized_tokens:
        return 0.75
    if "low" in normalized_tokens:
        return 0.5
    return None


def _normalize_confirmed_values(arguments: Mapping[str, object]) -> dict[str, object]:
    confirmed_values = arguments.get("confirmed_values")
    if isinstance(confirmed_values, Mapping):
        return _normalize_invoice_value_overrides(confirmed_values)
    return {}


def _normalize_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalize_date(value: object) -> str | None:
    text = _normalize_text(value)
    if text is None:
        return None

    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y.%m.%d"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return text


def _normalize_amount(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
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
        .replace(",", ".")
    )
    try:
        return float(Decimal(normalized))
    except (InvalidOperation, ValueError):
        return None


def _normalize_currency(value: object) -> str | None:
    text = _normalize_text(value)
    if text is None:
        return "EUR"
    if text == "€":
        return "EUR"
    return text.upper()


def _normalize_document_kind(value: object) -> str | None:
    text = _normalize_text(value)
    if text is None:
        return None
    return re.sub(r"[\s-]+", "_", text.lower())


def _normalize_line_items(value: object) -> list[dict[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []

    normalized_items: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        normalized_items.append(
            {
                "description": _normalize_text(item.get("description")),
                "quantity": _normalize_amount(item.get("quantity")),
                "unit_price": _normalize_amount(item.get("unit_price")),
                "amount": _normalize_amount(item.get("amount")),
                "tva_rate": _normalize_amount(item.get("tva_rate")),
            }
        )
    return normalized_items


def _line_items_value(value: object) -> list[object]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [item for item in value]


def _missing_core_fields(normalized_values: Mapping[str, object]) -> list[str]:
    missing_fields: list[str] = []
    # 中文注释：supplier_name 可空，不再参与 OCR core missing 计算。
    # 这里与 checker/autoconfirm/PRD09 intake 保持同一口径。
    if not normalized_values.get("invoice_date"):
        missing_fields.append("invoice_date")

    amount_ttc = normalized_values.get("amount_ttc")
    if not isinstance(amount_ttc, (int, float)) or amount_ttc <= 0:
        missing_fields.append("amount_ttc")
    return missing_fields


def _build_checker_inputs(
    *,
    normalized_values: Mapping[str, object],
    source_file_id: object,
    legal_risk_flags: list[str],
    missing_core_fields: list[str],
    amount_triangle_ok: bool | None,
) -> dict[str, object]:
    checker_legal_risk_flags = list(legal_risk_flags)
    document_kind = normalized_values.get("document_kind")
    if (
        document_kind in NON_FORMAL_DOCUMENT_KINDS
        and "NON_FINAL_DOCUMENT_KIND" not in checker_legal_risk_flags
    ):
        checker_legal_risk_flags.append("NON_FINAL_DOCUMENT_KIND")

    return {
        "core_field_presence": {
            # 中文注释：supplier_name 可空，因此 presence 只表达字段实际是否存在，
            # 不再参与 missing_core_fields 的硬阻断判断。
            "supplier_name": bool(normalized_values.get("supplier_name")),
            "invoice_date": "invoice_date" not in missing_core_fields,
            "amount_ttc": "amount_ttc" not in missing_core_fields,
        },
        "legal_risk_flags": checker_legal_risk_flags,
        "amount_triangle_ok": amount_triangle_ok,
        "document_kind": document_kind,
        "source_file_id": source_file_id,
    }


def _normalize_legal_risk_flags(value: object) -> list[str]:
    return _string_list(value)


def _resolve_amount_triangle_ok(
    *,
    explicit_value: object,
    normalized_values: Mapping[str, object],
) -> bool | None:
    if isinstance(explicit_value, bool):
        return explicit_value
    return _compute_amount_triangle_ok(normalized_values)


def _compute_amount_triangle_ok(normalized_values: Mapping[str, object]) -> bool | None:
    amount_ht = normalized_values.get("amount_ht")
    tva_amount = normalized_values.get("tva_amount")
    amount_ttc = normalized_values.get("amount_ttc")
    if not all(isinstance(item, (int, float)) for item in (amount_ht, tva_amount, amount_ttc)):
        return None
    normalized_amount_ht = float(cast(int | float, amount_ht))
    normalized_tva_amount = float(cast(int | float, tva_amount))
    normalized_amount_ttc = float(cast(int | float, amount_ttc))
    return abs((normalized_amount_ht + normalized_tva_amount) - normalized_amount_ttc) <= 0.01


def _resolve_source_file_id(
    arguments: Mapping[str, object],
    context: SkillContext,
) -> object:
    if "source_file_id" in arguments:
        return arguments["source_file_id"]
    if "file_id" in arguments:
        return arguments["file_id"]
    if "source_file_id" in context.metadata:
        return context.metadata["source_file_id"]
    return None
