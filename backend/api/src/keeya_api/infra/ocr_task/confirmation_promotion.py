from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from keeya_domain import VerificationStatus

from .models import OcrProcessingDecision

AUTO_CONFIRM_ACTOR: Final[str] = "system:ocr_runtime"
AUTO_CONFIRM_REASON: Final[str] = "auto_confirm_after_checker_pass"
_CONFIRMED_FIELD_KEYS: Final[tuple[str, ...]] = (
    "supplier_name",
    "supplier_siren",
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
    "document_type",
    "document_kind",
    "suggested_category_id",
    "category_id",
    "suggested_pcg_code",
    "pcg_account",
    "line_items",
    "line_items_json",
    "ocr_confidence",
)
@dataclass(frozen=True, slots=True)
class ConfirmedFieldsPromotion:
    confirmed_fields: dict[str, Any] | None
    override_by: str | None
    override_reason: str | None
    override_at: datetime | None

    @property
    def promoted(self) -> bool:
        return self.confirmed_fields is not None


def promote_confirmed_fields_after_checker_pass(
    *,
    decision: OcrProcessingDecision,
    normalized_values: Mapping[str, Any] | None,
    now: datetime,
) -> ConfirmedFieldsPromotion:
    """把 checker PASS 后的 normalized OCR 候选提升为正式确认字段。

    中文注释：这是 parse/provider 到 confirmed_value 的唯一自动晋升口。
    prompt 里的 `confirmed_values` 和 provider 输出都不能直接传进这里；调用方只允许
    传 deterministic normalization 的结果，并且必须已经得到 `PASS + 无人工动作`。
    """

    if (
        decision.verification_status is not VerificationStatus.PASS
        or decision.required_action_type is not None
    ):
        return _no_promotion()
    if normalized_values is None:
        return _no_promotion()

    confirmed_fields = _extract_confirmable_fields(normalized_values)
    if "ocr_confidence" not in confirmed_fields:
        confidence = _ocr_confidence_from_parsing_alias(normalized_values)
        if confidence is not None:
            # 中文注释：worker 正常会接收 skill normalization 生成的
            # `ocr_confidence`，但测试替身、恢复路径或未来调用方仍可能只传
            # PRD08 原始字段 `parsing_confidence`。自动确认提升口在写
            # confirmed_fields_json 前再补一次可确定的展示别名，保证
            # invoices.ocr_confidence 不因边界差异被静默丢弃；未知文本不猜值。
            confirmed_fields["ocr_confidence"] = confidence
    if not _has_auto_confirm_core(confirmed_fields):
        # 中文注释：理论上 checker PASS 已证明核心字段存在。这里再做一次本地守卫，
        # 防止伪造的 skill payload 声称 PASS 却没有可确认核心字段。
        return _no_promotion()

    return ConfirmedFieldsPromotion(
        confirmed_fields=confirmed_fields,
        override_by=AUTO_CONFIRM_ACTOR,
        override_reason=AUTO_CONFIRM_REASON,
        override_at=now,
    )


def _extract_confirmable_fields(values: Mapping[str, Any]) -> dict[str, Any]:
    confirmed_fields: dict[str, Any] = {}
    for key in _CONFIRMED_FIELD_KEYS:
        if key not in values:
            continue
        value = values[key]
        if value in (None, "", [], {}):
            continue
        confirmed_fields[key] = _json_safe_value(value)
    return confirmed_fields


def _has_auto_confirm_core(values: Mapping[str, Any]) -> bool:
    invoice_date = values.get("invoice_date")
    amount_ttc = _nonzero_decimal(values.get("amount_ttc"))
    # 中文注释：supplier_name 在 PRD08 confirmed voucher record 中可空。
    # 自动提升 confirmed_fields 时只用日期和非零 TTC 金额做本地防伪守卫；
    # 贷项发票是合法负数金额，不能因为小于 0 被误判为核心字段缺失。
    return (
        isinstance(invoice_date, str)
        and bool(invoice_date.strip())
        and amount_ttc is not None
    )


def _nonzero_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return amount if amount != 0 else None


def _json_safe_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe_value(item) for item in value]
    return value


def _ocr_confidence_from_parsing_alias(values: Mapping[str, Any]) -> float | None:
    explicit_confidence = _numeric_confidence(values.get("ocr_confidence"))
    if explicit_confidence is not None:
        return explicit_confidence
    explicit_label_confidence = _confidence_label(values.get("ocr_confidence"))
    if explicit_label_confidence is not None:
        return explicit_label_confidence
    return _confidence_label(values.get("parsing_confidence"))


def _confidence_label(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    normalized_tokens = {token.casefold() for token in value.replace("_", " ").split()}
    if "high" in normalized_tokens:
        return 0.95
    if "medium" in normalized_tokens:
        return 0.75
    if "low" in normalized_tokens:
        return 0.5
    return None


def _numeric_confidence(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        confidence = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if confidence < 0 or confidence > 1:
        return None
    return round(confidence, 4)


def _no_promotion() -> ConfirmedFieldsPromotion:
    return ConfirmedFieldsPromotion(
        confirmed_fields=None,
        override_by=None,
        override_reason=None,
        override_at=None,
    )


__all__ = [
    "AUTO_CONFIRM_ACTOR",
    "AUTO_CONFIRM_REASON",
    "ConfirmedFieldsPromotion",
    "promote_confirmed_fields_after_checker_pass",
]
