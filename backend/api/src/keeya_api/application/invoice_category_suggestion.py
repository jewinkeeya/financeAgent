"""凭证已确认字段的本地分类建议。

本模块只处理 OCR confirmed_fields 已经可信后的轻量建议，不调用 LLM、不读取
raw/normalized OCR 候选值，也不创建分类结果。正式交易分类仍由 PRD09 分类链路负责。
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class InvoiceCategorySuggestion:
    """投影到 invoices 表的保守建议结果。"""

    category_id: str
    pcg_code: str
    reason_code: str
    matched_keywords: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _InvoiceCategoryRule:
    """单条本地规则：用业务可解释的文本证据映射到一个 PCG 候选。"""

    category_id: str
    pcg_code: str
    reason_code: str
    keywords: tuple[str, ...]
    industry_aliases: tuple[str, ...] = ()


_EXPLICIT_CATEGORY_FIELD_KEYS = (
    "suggested_category_id",
    "category_id",
    "suggested_pcg_code",
    "pcg_account",
)

# 中文注释：这些规则只覆盖高置信、高频且可解释的费用类型。它们不是完整会计引擎；
# 未命中时必须返回 None，交给 PRD09 既有规则记忆、关键词规则和 LLM fallback 处理。
_RULES: tuple[_InvoiceCategoryRule, ...] = (
    _InvoiceCategoryRule(
        category_id="software_saas",
        pcg_code="6135",
        reason_code="invoice_line_items.software_saas",
        keywords=(
            "bitdefender",
            "gravityzone",
        ),
    ),
    _InvoiceCategoryRule(
        category_id="telecom_internet",
        pcg_code="626",
        reason_code="invoice_line_items.telecom_internet",
        keywords=(
            "orange",
            "sfr",
            "bouygues",
            "freebox",
            "telecom",
            "internet",
            "fibre",
            "fiber",
            "telephone",
            "phone",
            "mobile",
            "forfait",
            # 中文注释：Invoices2021 中 Bite 的发票行项目是拉脱维亚语。
            # 这些词只作为“电信/互联网服务”强证据关键词，不把供应商名外的
            # 任意普通月费默认归到 626。
            "bite",
            "internets",
            "bite internets",
            "bizness neierobezots",
            "zvaniem",
            "iszinam",
        ),
    ),
    _InvoiceCategoryRule(
        category_id="travel_transport",
        pcg_code="6251",
        reason_code="invoice_line_items.travel_transport",
        keywords=(
            "sncf",
            "tgv",
            "train",
            "taxi",
            "uber",
            "parking",
            "peage",
            "hotel",
            "flight",
            "air france",
            "billet",
        ),
    ),
    _InvoiceCategoryRule(
        category_id="meals_reception",
        pcg_code="6257",
        reason_code="invoice_line_items.meals_reception",
        keywords=(
            "restaurant",
            "cafe",
            "repas",
            "dejeuner",
            "diner",
            "lunch",
            "meal",
            "catering",
            "client meeting",
            "reception",
        ),
    ),
    _InvoiceCategoryRule(
        category_id="software_saas",
        pcg_code="6135",
        reason_code="invoice_line_items.software_saas",
        keywords=(
            "saas",
            "software",
            "logiciel",
            "subscription",
            "abonnement",
            "license",
            "licence",
            "cloud",
            "hosting",
            "github",
            "gitlab",
            "figma",
            "notion",
            "slack",
            "zoom",
            "adobe",
            "aws",
            "azure",
        ),
    ),
    _InvoiceCategoryRule(
        category_id="office_supplies",
        pcg_code="6064",
        reason_code="invoice_line_items.office_supplies",
        keywords=(
            "office supplies",
            "fourniture",
            "stationery",
            "papier",
            "paper",
            "toner",
            "printer",
            "cartouche",
            "enveloppe",
            "bureau",
        ),
    ),
    _InvoiceCategoryRule(
        category_id="raw_materials",
        pcg_code="601",
        reason_code="invoice_line_items.raw_materials",
        keywords=(
            "microcapsule",
            "microcapsules",
            "perfluoro",
            "chemical",
            "chemicals",
            "reagent",
            "laboratory consumable",
            "raw material",
            "matiere premiere",
            "matieres premieres",
        ),
        # 中文注释：当前真实公司画像可能仍存 onboarding 数字码（如 061），
        # 而 PCG 601 主数据按业务语义标注为 production。这里仅对“材料/化学品”
        # 这类行项目强证据规则补 production 别名，不改变 PCG 主数据，也不影响
        # 前端分类目录可见性或正式分类链路。
        industry_aliases=("production",),
    ),
    _InvoiceCategoryRule(
        category_id="utilities",
        pcg_code="6061",
        reason_code="invoice_line_items.utilities",
        keywords=(
            "edf",
            "electricite",
            "electricity",
            "energie",
            "energy",
            "water",
            "eau",
            "gas",
            "gaz",
            "intergaz",
            "gāzes",
            "gazes",
            "balons",
            "propāns",
            "propans",
        ),
    ),
    _InvoiceCategoryRule(
        category_id="professional_fees",
        pcg_code="6226",
        reason_code="invoice_line_items.professional_fees",
        keywords=(
            "honoraires",
            "lawyer",
            "avocat",
            "audit",
            "accounting",
            "comptable",
            "consulting",
            "consultant",
            "legal",
            "skrivanek",
            "tulkojums",
            "tulkojuma",
            "tulkosana",
            "translation",
            "notarial",
            "apliecinajums",
            "apliecinājums",
        ),
    ),
    _InvoiceCategoryRule(
        category_id="subcontracted_services",
        pcg_code="604",
        reason_code="invoice_line_items.subcontracted_services",
        keywords=(
            "delivery and installation",
            "passive fire",
            "fire protection",
            "fire extinguishing",
            "piegade un uzstadisana",
            "piegāde un uzstādīšana",
            "piegades",
            "piegādes",
            "uzstadisanas",
            "uzstādīšanas",
            "ugunsdzesibas",
            "ugunsdzēsības",
            "поставка и установка",
            "пожаротушения",
            "пожаротушение",
        ),
    ),
)


def suggest_invoice_category_from_confirmed_fields(
    confirmed_fields: Mapping[str, Any],
    *,
    candidate_pcg_categories: Sequence[Mapping[str, Any]],
    industry_type: str | None,
) -> InvoiceCategorySuggestion | None:
    """从已确认凭证字段生成本地分类建议。

    中文注释：
    1. 输入必须是 confirmed_fields，避免 raw/normalized OCR 候选绕过可信边界；
    2. 已有 category/PCG 时直接返回 None，由调用方保留人工或上游确认值；
    3. 只有命中当前有效、可人工分类且行业范围允许的 PCG 时才返回建议；
    4. 未命中时不写默认值，避免把不确定分类伪装成财务事实。
    """

    if _has_explicit_category(confirmed_fields):
        return None
    haystack = _invoice_haystack(confirmed_fields)
    if not haystack:
        return None
    for rule in _RULES:
        allowed_pcg_codes = _allowed_pcg_codes(
            candidate_pcg_categories,
            industry_type=industry_type,
            industry_aliases=rule.industry_aliases,
        )
        if rule.pcg_code not in allowed_pcg_codes:
            continue
        matched_keywords = tuple(
            keyword for keyword in rule.keywords if _keyword_matches(haystack, keyword)
        )
        if matched_keywords:
            return InvoiceCategorySuggestion(
                category_id=rule.category_id,
                pcg_code=rule.pcg_code,
                reason_code=rule.reason_code,
                matched_keywords=matched_keywords,
            )
    return None


def category_id_for_pcg_code(pcg_code: str | None) -> str | None:
    """把已存在 PCG 建议转换成当前本地规则里的通俗 category。"""

    normalized_pcg_code = _optional_string(pcg_code)
    if normalized_pcg_code is None:
        return None
    for rule in _RULES:
        if rule.pcg_code == normalized_pcg_code:
            return rule.category_id
    return None


def _has_explicit_category(confirmed_fields: Mapping[str, Any]) -> bool:
    return any(_optional_string(confirmed_fields.get(key)) for key in _EXPLICIT_CATEGORY_FIELD_KEYS)


def _allowed_pcg_codes(
    candidate_pcg_categories: Sequence[Mapping[str, Any]],
    *,
    industry_type: str | None,
    industry_aliases: Sequence[str] = (),
) -> set[str]:
    normalized_industry = _normalize_text(industry_type or "generic")
    # 中文注释：`industry_scope` 仍以 PCG 主数据为边界；少数规则可以传入业务语义别名，
    # 用来弥合公司画像还停留在数字码、而 PCG 主数据使用 production/service 等
    # 语义码的过渡差异。别名只对当前规则生效，不扩大其它分类建议。
    normalized_industries = {normalized_industry, "generic"} | {
        _normalize_text(alias) for alias in industry_aliases if _normalize_text(alias)
    }
    allowed: set[str] = set()
    for row in candidate_pcg_categories:
        pcg_code = _optional_string(row.get("pcg_code"))
        if pcg_code is None:
            continue
        if _is_false(row.get("is_active")) or _is_false(
            row.get("allow_manual_classification")
        ):
            continue
        scopes = _string_list(row.get("industry_scope"))
        normalized_scopes = {_normalize_text(scope) for scope in scopes}
        if normalized_scopes and normalized_scopes.isdisjoint(normalized_industries):
            continue
        allowed.add(pcg_code)
    return allowed


def _invoice_haystack(confirmed_fields: Mapping[str, Any]) -> str:
    text_parts: list[str] = []
    for key in (
        "supplier_name",
        "merchant_name",
        "vendor_name",
        "document_type",
        "document_kind",
        "expense_type",
        "invoice_number",
    ):
        value = _optional_string(confirmed_fields.get(key))
        if value is not None:
            text_parts.append(value)
    for item in _line_item_mappings(confirmed_fields.get("line_items_json")):
        text_parts.extend(_line_item_texts(item))
    for item in _line_item_mappings(confirmed_fields.get("line_items")):
        text_parts.extend(_line_item_texts(item))
    return _normalize_text(" ".join(text_parts))


def _line_item_texts(item: Mapping[str, Any]) -> list[str]:
    texts: list[str] = []
    for key in ("description", "label", "name", "product_name", "service_name", "category_hint"):
        value = _optional_string(item.get(key))
        if value is not None:
            texts.append(value)
    return texts


def _line_item_mappings(value: Any) -> list[Mapping[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _keyword_matches(haystack: str, keyword: str) -> bool:
    normalized_keyword = _normalize_text(keyword)
    if not normalized_keyword:
        return False
    if " " in normalized_keyword:
        return normalized_keyword in haystack
    return normalized_keyword in set(haystack.split())


def _normalize_text(value: Any) -> str:
    text = str(value).strip().lower()
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    without_marks = "".join(
        character for character in decomposed if unicodedata.category(character) != "Mn"
    )
    normalized_characters = [
        character if character.isalnum() else " " for character in without_marks
    ]
    return " ".join("".join(normalized_characters).split())


def _is_false(value: Any) -> bool:
    if isinstance(value, bool):
        return value is False
    if isinstance(value, int):
        return value == 0
    if isinstance(value, str):
        return value.strip().lower() in {"false", "0", "no"}
    return False


def _optional_string(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        normalized = value.strip()
        return [normalized] if normalized else []
    if isinstance(value, Sequence):
        return [str(item).strip() for item in value if str(item).strip()]
    return []
