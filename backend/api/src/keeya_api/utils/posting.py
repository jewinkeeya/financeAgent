from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from hashlib import sha1

from keeya_api.constants.posting import POSTING_LINK_REF_KEYS
from keeya_domain import AccountingEventType


def resolve_posting_target(
    *,
    approval_ticket_id: str | None,
    transaction_id: str | None,
) -> tuple[str, str]:
    if bool(approval_ticket_id) == bool(transaction_id):
        raise ValueError("exactly one of approval_ticket_id or transaction_id is required")
    if approval_ticket_id is not None:
        return "approval", approval_ticket_id
    if transaction_id is None:
        raise ValueError("transaction_id is required")
    return "transaction", transaction_id


def build_recognition_idempotency_key(
    *,
    company_id: str,
    ticket_id: str,
    event_type: AccountingEventType,
    classification_version: int,
) -> str:
    return (
        f"recognition:{company_id}:{ticket_id}:{event_type.value}:{classification_version}"
    )


def build_settlement_idempotency_key(
    *,
    company_id: str,
    allocation_group_id: str,
    event_type: AccountingEventType,
    ticket_ids: Iterable[str],
    bank_transaction_ids: Iterable[str],
) -> str:
    sorted_ticket_ids = ",".join(sorted({ticket_id for ticket_id in ticket_ids if ticket_id}))
    sorted_bank_transaction_ids = ",".join(
        sorted({transaction_id for transaction_id in bank_transaction_ids if transaction_id})
    )
    return (
        "settlement:"
        f"{company_id}:{allocation_group_id}:{event_type.value}:"
        f"{sorted_ticket_ids}:{sorted_bank_transaction_ids}"
    )


def build_direct_bank_expense_idempotency_key(
    *,
    company_id: str,
    transaction_id: str,
    classification_version: int,
) -> str:
    return f"direct_bank_expense:{company_id}:{transaction_id}:{classification_version}"


def build_stable_object_id(prefix: str, *parts: object) -> str:
    payload = "::".join(str(part) for part in parts)
    digest = sha1(payload.encode("utf-8"), usedforsecurity=False).hexdigest()[:24]
    return f"{prefix}{digest}"


def build_entry_no(*, event_id: str, entry_date: datetime) -> str:
    normalized_date = ensure_utc(entry_date).strftime("%Y%m%d")
    return f"JE-{normalized_date}-{event_id[-8:]}"


def empty_posting_refs() -> dict[str, list[str]]:
    return {key: [] for key in POSTING_LINK_REF_KEYS}


def merge_posting_refs(
    current_refs: Mapping[str, object] | None,
    updates: Mapping[str, Iterable[str]],
) -> dict[str, list[str]]:
    normalized = empty_posting_refs()
    if current_refs is not None:
        for key in POSTING_LINK_REF_KEYS:
            normalized[key] = _normalize_string_list(current_refs.get(key))
    for key, values in updates.items():
        normalized[key] = _merge_string_lists(normalized.get(key, []), values)
    return normalized


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def isoformat_or_none(value: datetime | None) -> str | None:
    if value is None:
        return None
    return ensure_utc(value).isoformat()


def fiscal_year_for_date(value: datetime) -> int:
    return ensure_utc(value).year


def period_key_for_date(value: datetime) -> str:
    return ensure_utc(value).strftime("%Y-%m")


def extract_payment_execution_ref(match_evidence_json: object) -> str | None:
    if not isinstance(match_evidence_json, Mapping):
        return None
    payment_execution_ref = match_evidence_json.get("payment_execution_ref")
    if payment_execution_ref is None:
        return None
    return str(payment_execution_ref)


def extract_payment_export_batch_no(match_evidence_json: object) -> str | None:
    if not isinstance(match_evidence_json, Mapping):
        return None
    payment_export_batch_no = match_evidence_json.get("payment_export_batch_no")
    if payment_export_batch_no is None:
        return None
    return str(payment_export_batch_no)


def _normalize_string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if item is not None]


def _merge_string_lists(current_values: Iterable[str], new_values: Iterable[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for item in list(current_values) + list(new_values):
        normalized_item = str(item)
        if normalized_item in seen:
            continue
        seen.add(normalized_item)
        merged.append(normalized_item)
    return merged
