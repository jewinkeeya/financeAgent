from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Final, Literal

from keeya_skills.ingestion.invoice_autoconfirm_signals import EnhancementSignals
from keeya_skills.ingestion.invoice_document_type_matrix import (
    NON_VOUCHER_DOCUMENT,
    classify_document_type,
)
from keeya_skills.ingestion.invoice_legal_element_validator import validate_legal_elements

AutoconfirmOutcome = Literal["PASS", "WARN", "FAIL"]

# 中文注释：supplier_name 是可空 OCR 候选，不参与自动确认硬核心。
# 自动确认只要求 TTC 金额为正且 invoice_date 可用；供应商名有值时仍会被保留。
CORE_FIELDS: Final[tuple[str, ...]] = ("amount_ttc", "invoice_date")
FILE_CORRUPTED: Final[str] = "FILE_CORRUPTED"
OCR_CORE_FIELDS_INSUFFICIENT: Final[str] = "OCR_CORE_FIELDS_INSUFFICIENT"
OCR_CORE_FIELD_PARTIAL_MISSING: Final[str] = "OCR_CORE_FIELD_PARTIAL_MISSING"
PARSING_CONFIDENCE_LOW: Final[str] = "PARSING_CONFIDENCE_LOW"
ENHANCED_AUTOCONFIRM: Final[str] = "ENHANCED_AUTOCONFIRM"
ALLOWED_AUTOCONFIRM_DOCUMENT_TYPES: Final[frozenset[str]] = frozenset({"facture", "receipt"})


@dataclass(frozen=True, slots=True)
class AutoconfirmDecision:
    outcome: AutoconfirmOutcome
    reason_codes: tuple[str, ...]
    missing_core_fields: tuple[str, ...]


def decide_autoconfirm(
    *,
    ocr_json: Mapping[str, object],
    enhancement_signals: EnhancementSignals | None = None,
    file_usable: bool = True,
) -> AutoconfirmDecision:
    if not file_usable:
        return AutoconfirmDecision("FAIL", (FILE_CORRUPTED,), ())

    missing_core_fields = _missing_core_fields(ocr_json)
    if missing_core_fields:
        if len(missing_core_fields) > 1:
            return AutoconfirmDecision(
                "FAIL",
                (OCR_CORE_FIELDS_INSUFFICIENT,),
                missing_core_fields,
            )
        return AutoconfirmDecision(
            "FAIL",
            (OCR_CORE_FIELD_PARTIAL_MISSING,),
            missing_core_fields,
        )

    document_type = classify_document_type(ocr_json)
    if document_type not in ALLOWED_AUTOCONFIRM_DOCUMENT_TYPES:
        return AutoconfirmDecision("FAIL", (NON_VOUCHER_DOCUMENT,), ())

    legal_result = validate_legal_elements(ocr_json)
    if legal_result.status == "FAIL":
        return AutoconfirmDecision("FAIL", legal_result.reason_codes, ())
    if legal_result.status == "WARN":
        return AutoconfirmDecision(
            "WARN",
            _append_low_confidence_reason(legal_result.reason_codes, ocr_json),
            (),
        )

    reason_codes: tuple[str, ...] = ()
    if enhancement_signals is not None and _has_enhancement_hit(enhancement_signals):
        reason_codes = (ENHANCED_AUTOCONFIRM,)
    return AutoconfirmDecision("PASS", reason_codes, ())


def _missing_core_fields(ocr_json: Mapping[str, object]) -> tuple[str, ...]:
    missing_fields: list[str] = []
    for field_name in CORE_FIELDS:
        if field_name == "amount_ttc":
            amount_ttc = _to_decimal(ocr_json.get(field_name))
            if amount_ttc is None or amount_ttc <= 0:
                missing_fields.append(field_name)
            continue

        if _to_non_empty_text(ocr_json.get(field_name)) is None:
            missing_fields.append(field_name)

    return tuple(missing_fields)


def _append_low_confidence_reason(
    reason_codes: tuple[str, ...],
    ocr_json: Mapping[str, object],
) -> tuple[str, ...]:
    confidence = _to_normalized_text(
        ocr_json.get("parsing_confidence", ocr_json.get("ocr_confidence"))
    )
    if confidence != "low":
        return reason_codes
    return _append_reason_code(reason_codes, PARSING_CONFIDENCE_LOW)


def _has_enhancement_hit(signals: EnhancementSignals) -> bool:
    return (
        signals.approval_context_match
        or signals.transaction_candidate_match
        or signals.supplier_trust_hit
    )


def _append_reason_code(reason_codes: tuple[str, ...], reason_code: str) -> tuple[str, ...]:
    if reason_code in reason_codes:
        return reason_codes
    return (*reason_codes, reason_code)


def _to_non_empty_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _to_normalized_text(value: object) -> str | None:
    text = _to_non_empty_text(value)
    if text is None:
        return None
    return text.lower()


def _to_decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


__all__ = [
    "AutoconfirmDecision",
    "AutoconfirmOutcome",
    "CORE_FIELDS",
    "decide_autoconfirm",
]
