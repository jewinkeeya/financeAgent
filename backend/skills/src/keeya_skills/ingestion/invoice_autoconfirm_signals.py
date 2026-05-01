from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True, slots=True)
class EnhancementSignals:
    approval_context_match: bool
    transaction_candidate_match: bool
    supplier_trust_hit: bool
    ocr_confidence_high: bool


def approval_context_match(
    ocr_json: Mapping[str, object],
    approval_ref: Mapping[str, object] | None,
) -> bool:
    if approval_ref is None:
        return False

    amount_match = _amount_matches(
        _to_decimal(ocr_json.get("amount_ttc")),
        _to_decimal(_first_value(approval_ref, ("amount_ttc", "expected_amount", "amount"))),
    )
    if amount_match is not True:
        return False

    for ocr_key, approval_keys in (
        ("invoice_date", ("invoice_date", "expense_date", "approval_date")),
        ("supplier_name", ("supplier_name", "merchant_name", "title")),
    ):
        ocr_value = _first_text(ocr_json, (ocr_key,))
        approval_value = _first_text(approval_ref, approval_keys)
        if ocr_value is None or approval_value is None:
            continue
        if ocr_key == "invoice_date":
            if _to_date(ocr_value) != _to_date(approval_value):
                return False
        elif _normalize_text(ocr_value) != _normalize_text(approval_value):
            return False

    return True


def transaction_candidate_match(
    ocr_json: Mapping[str, object],
    txn_candidates: Iterable[Mapping[str, object]],
) -> bool:
    invoice_amount = _to_decimal(ocr_json.get("amount_ttc"))
    invoice_date = _to_date(_first_text(ocr_json, ("invoice_date",)))

    if invoice_amount is None:
        return False

    for candidate in txn_candidates:
        candidate_amount = _to_decimal(_first_value(candidate, ("amount", "amount_ttc")))
        if _amount_matches(invoice_amount, candidate_amount) is not True:
            continue

        candidate_date = _to_date(
            _first_text(candidate, ("transaction_date", "booking_date", "date"))
        )
        if invoice_date is not None and candidate_date is not None:
            if abs((candidate_date - invoice_date).days) > 7:
                continue

        return True

    return False


def supplier_trust_hit(
    ocr_json: Mapping[str, object],
    confirmed_history: Iterable[Mapping[str, object]],
) -> bool:
    supplier_name = _normalize_text(_first_text(ocr_json, ("supplier_name",)))
    if supplier_name is None:
        return False

    confirmed_matches = 0
    for history_row in confirmed_history:
        history_supplier = _normalize_text(_first_text(history_row, ("supplier_name", "supplier")))
        if history_supplier != supplier_name:
            continue

        confirmed = history_row.get("confirmed")
        if confirmed is False:
            continue

        confirmed_matches += 1
        if confirmed_matches >= 2:
            return True

    return False


def ocr_confidence_high(ocr_json: Mapping[str, object]) -> bool:
    confidence = _normalize_text(
        _first_value(ocr_json, ("ocr_confidence", "parsing_confidence"))
    )
    return confidence == "high"


def _first_value(mapping: Mapping[str, object], keys: tuple[str, ...]) -> object | None:
    for key in keys:
        if key in mapping:
            return mapping.get(key)
    return None


def _first_text(mapping: Mapping[str, object], keys: tuple[str, ...]) -> str | None:
    value = _first_value(mapping, keys)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalize_text(value: object | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    return text or None


def _to_decimal(value: object | None) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value)).copy_abs()
    except (InvalidOperation, ValueError):
        return None


def _to_date(value: str | None) -> date | None:
    if value is None:
        return None
    normalized = value.replace("/", "-")
    try:
        return date.fromisoformat(normalized)
    except ValueError:
        return None


def _amount_matches(left: Decimal | None, right: Decimal | None) -> bool | None:
    if left is None or right is None:
        return None
    return (left - right).copy_abs() <= Decimal("0.01")


__all__ = [
    "EnhancementSignals",
    "approval_context_match",
    "ocr_confidence_high",
    "supplier_trust_hit",
    "transaction_candidate_match",
]
