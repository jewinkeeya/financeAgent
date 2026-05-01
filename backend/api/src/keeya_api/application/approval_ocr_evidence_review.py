"""审批草稿里的 OCR 凭证 Review 归一化。

这个模块只处理“审批草稿能否继续提交”的 UI 侧复核语义：
OCR checker 的 FAIL / WARN 原始事实仍保留在 evidence item 上，但进入审批草稿后，
可由申请人 Review 的问题不再作为审批状态机的硬阻断原因。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation

REVIEWED_OCR_EVIDENCE_STATUS = "reviewed"
REVIEWABLE_OCR_EVIDENCE_BLOCKING_CODES = frozenset(
    {
        "ocr_evidence_failed",
        "ocr_evidence_missing_core_fields",
        "ocr_evidence_pending_confirmation",
    }
)
_REVIEW_FIELD_ALIASES = {
    "pcg_code": "pcg_account",
    "vat_amount": "tva_amount",
    "vat_rate": "tva_rate",
    "vendor_name": "supplier_name",
    "voucher_type": "document_type",
}
_REVIEW_FIELD_KEYS = frozenset(
    {
        "amount_ht",
        "amount_ttc",
        "buyer_name",
        # AI 编辑注释：分类字段是审批草稿 Review 的建议元数据。
        # 保存它们是为了让提交后的凭证 projection 带上用户确认过的候选分类；
        # 它们不参与 OCR 核心字段门禁，也不能代表正式 PRD09 分类。
        "category_id",
        "currency",
        "document_type",
        "due_date",
        "invoice_date",
        "invoice_number",
        "pcg_account",
        "suggested_category_id",
        "suggested_pcg_code",
        "supplier_name",
        "supplier_siren",
        "supplier_tva_no",
        "tva_amount",
        "tva_rate",
    }
)


def normalize_approval_ocr_precheck_for_review(
    precheck: Mapping[str, object],
    *,
    evidence_reviews: Sequence[Mapping[str, object]] = (),
) -> dict[str, object]:
    """把可 Review 的 OCR 阻断码降级为 warning，并套用用户复核字段。"""

    review_by_source_file_id = _evidence_reviews_by_source_file_id(evidence_reviews)
    normalized_items: list[dict[str, object]] = []
    warning_codes = [
        *_string_list(precheck.get("ocr_evidence_warnings")),
        *_string_list(precheck.get("warning_codes")),
    ]
    blocking_codes: list[str] = []

    # 中文注释：resolver 仍负责表达 OCR 事实；这里仅在审批草稿上下文里把
    # FAIL / WARN / pending-confirmation 这类“申请人可复核”的问题从 hard block
    # 移到 warning。missing OCR result、source collision 等不可复核状态继续阻断。
    for item in _mapping_list(precheck.get("ocr_evidence_items")):
        source_file_id = _nullable_str(item.get("source_file_id"))
        review = review_by_source_file_id.get(source_file_id or "")
        next_item = _apply_evidence_review(item, review)
        item_blocking_codes = _string_list(next_item.get("blocking_codes"))
        reviewable_codes = [
            code for code in item_blocking_codes if code in REVIEWABLE_OCR_EVIDENCE_BLOCKING_CODES
        ]
        hard_blocking_codes = [
            code
            for code in item_blocking_codes
            if code not in REVIEWABLE_OCR_EVIDENCE_BLOCKING_CODES
        ]
        next_item["warning_codes"] = _dedupe(
            [*_string_list(next_item.get("warning_codes")), *reviewable_codes]
        )
        next_item["blocking_codes"] = hard_blocking_codes
        warning_codes.extend(_string_list(next_item.get("warning_codes")))
        blocking_codes.extend(hard_blocking_codes)
        normalized_items.append(next_item)

    for code in _string_list(precheck.get("blocking_codes")):
        if code in REVIEWABLE_OCR_EVIDENCE_BLOCKING_CODES:
            warning_codes.append(code)
        else:
            blocking_codes.append(code)

    unique_blocking_codes = _dedupe(blocking_codes)
    unique_warning_codes = _dedupe(warning_codes)
    return {
        **{str(key): value for key, value in precheck.items()},
        "ocr_evidence_items": normalized_items,
        "ocr_evidence_warnings": unique_warning_codes,
        "warning_codes": unique_warning_codes,
        "blocking_codes": unique_blocking_codes,
        "consumer_readiness": "blocked" if unique_blocking_codes else "ready",
    }


def build_approval_evidence_review_record(
    *,
    source_file_id: str,
    reviewed_fields: Mapping[str, object],
    reviewed_at: str,
    reviewed_by: str,
) -> dict[str, object]:
    """构建 workflow_context 中保存的凭证 Review 记录。"""

    return {
        "source_file_id": source_file_id,
        "reviewed_at": reviewed_at,
        "reviewed_by": reviewed_by,
        "reviewed_fields": sanitize_approval_evidence_review_fields(reviewed_fields),
    }


def sanitize_approval_evidence_review_fields(
    fields: Mapping[str, object],
) -> dict[str, object]:
    """只接受审批凭证详情页已经公开的关键字段，避免把任意 JSON 写进草稿。"""

    sanitized: dict[str, object] = {}
    for raw_key, raw_value in fields.items():
        key = _REVIEW_FIELD_ALIASES.get(str(raw_key), str(raw_key))
        if key not in _REVIEW_FIELD_KEYS:
            continue
        value = _sanitize_review_field_value(key=key, value=raw_value)
        if value is None:
            continue
        sanitized[key] = value
    return sanitized


def _apply_evidence_review(
    item: Mapping[str, object],
    review: Mapping[str, object] | None,
) -> dict[str, object]:
    next_item = {str(key): value for key, value in item.items()}
    if review is None:
        return next_item
    if _nullable_str(item.get("evidence_status")) == "confirmed":
        # 中文注释：提交审批成功后，Review 字段会晋升为正式 confirmed 凭证字段。
        # canonical OCR 详情应以 confirmed 事实为准，不能再被草稿 evidence_reviews 覆盖回 Review。
        return next_item

    reviewed_fields = _mapping(review.get("reviewed_fields")) or {}
    for key, value in reviewed_fields.items():
        next_item[str(key)] = value
    next_item["evidence_status"] = REVIEWED_OCR_EVIDENCE_STATUS
    next_item["reviewed_fields"] = reviewed_fields
    next_item["reviewed_at"] = _nullable_str(review.get("reviewed_at"))
    next_item["reviewed_by"] = _nullable_str(review.get("reviewed_by"))
    return next_item


def _sanitize_review_field_value(*, key: str, value: object) -> object | None:
    if value is None or isinstance(value, bool):
        return None
    if key == "currency":
        text = _nullable_str(value)
        return text.upper() if text and len(text) == 3 else None
    if key in {"amount_ht", "amount_ttc", "tva_amount", "tva_rate"}:
        return _decimal_number(value)
    text = _nullable_str(value)
    if text is not None:
        return text
    if isinstance(value, (int, float)):
        return value
    return None


def _decimal_number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        decimal_value = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not decimal_value.is_finite():
        return None
    return float(decimal_value)


def _evidence_reviews_by_source_file_id(
    evidence_reviews: Sequence[Mapping[str, object]],
) -> dict[str, dict[str, object]]:
    reviews: dict[str, dict[str, object]] = {}
    for review in evidence_reviews:
        source_file_id = _nullable_str(review.get("source_file_id"))
        if source_file_id is None:
            continue
        reviews[source_file_id] = {str(key): value for key, value in review.items()}
    return reviews


def _mapping_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    return [
        {str(key): item_value for key, item_value in item.items()}
        for item in value
        if isinstance(item, Mapping)
    ]


def _mapping(value: object) -> dict[str, object] | None:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return None


def _string_list(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    return [str(item) for item in value if str(item).strip()]


def _nullable_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _dedupe(values: Sequence[str]) -> list[str]:
    output: list[str] = []
    for value in values:
        text = value.strip()
        if not text or text in output:
            continue
        output.append(text)
    return output
