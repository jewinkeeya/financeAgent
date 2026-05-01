"""Derived open item projection for 09.05 clearing state.

本模块不持久化 `open_account_items` 表，而是从 posted accounting events、
settlement allocation 和审批单信息即时推导未清项。这样当前阶段可以先统一
口径，后续若需要性能优化，再把同一 contract 落成物化表。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection

from migrations.schema import accounting_events, approval_tickets, reconciliation_allocations

_RECOGNITION_EVENT_TYPES = {
    "employee_reimbursement_recognition",
    "expense_recognition",
    "revenue_recognition",
}
_SETTLEMENT_EVENT_TYPES = {
    "employee_reimbursement_settlement",
    "supplier_settlement",
    "customer_collection",
}
_CLEARING_PCG_BY_RECOGNITION = {
    "employee_reimbursement_recognition": "4671",
    "expense_recognition": "401",
    "revenue_recognition": "411",
}


@dataclass(frozen=True)
class OpenAccountItemProjection:
    """09.05 未清项推导结果。"""

    company_id: str
    approval_ticket_id: str
    source_line_id: str
    clearing_pcg_code: str
    currency: str
    original_amount_minor: int
    settled_amount_minor: int
    remaining_amount_minor: int
    status: str
    due_date: datetime
    due_date_source: str
    aging_bucket: str
    trace_refs: dict[str, list[str]]


def project_open_items_for_approval(
    connection: Connection,
    *,
    company_id: str,
    approval_ticket_id: str,
    as_of_date: datetime | None = None,
) -> list[OpenAccountItemProjection]:
    """按审批单推导未清项。

    AI 编辑注释：
    这里故意不读取 `approval_posting_links.allocation_group_id` 单值。部分清账、
    多笔银行流水清一张审批单、一笔银行流水清多张审批单都会产生多个
    allocation_group；余额必须从 posted recognition + posted settlement +
    reconciliation_allocations 的组合关系推导。
    """

    as_of = as_of_date or datetime.now(UTC)
    approval_row = connection.execute(
        select(approval_tickets).where(
            approval_tickets.c.company_id == company_id,
            approval_tickets.c.id == approval_ticket_id,
        )
    ).mappings().one()
    recognition_rows = _posted_events_for_ticket(
        connection,
        company_id=company_id,
        approval_ticket_id=approval_ticket_id,
        event_types=_RECOGNITION_EVENT_TYPES,
    )
    settlement_rows = _posted_events_for_ticket(
        connection,
        company_id=company_id,
        approval_ticket_id=approval_ticket_id,
        event_types=_SETTLEMENT_EVENT_TYPES,
    )
    settlements_by_source_line = _settled_amounts_by_source_line(
        connection,
        company_id=company_id,
        approval_ticket_id=approval_ticket_id,
        settlement_rows=settlement_rows,
    )

    items: list[OpenAccountItemProjection] = []
    for row in recognition_rows:
        payload = _payload(row)
        source_line_id = str(payload.get("source_line_id") or approval_ticket_id)
        original_amount = abs(int(row["amount_minor"]))
        settled_amount = settlements_by_source_line.get(source_line_id, 0)
        remaining_amount = original_amount - settled_amount
        if remaining_amount < 0:
            raise ValueError(
                "open item remaining amount is negative for "
                f"{approval_ticket_id}/{source_line_id}"
            )
        due_date, due_date_source = _resolve_due_date(approval_row, row)
        items.append(
            OpenAccountItemProjection(
                company_id=company_id,
                approval_ticket_id=approval_ticket_id,
                source_line_id=source_line_id,
                clearing_pcg_code=_CLEARING_PCG_BY_RECOGNITION.get(
                    str(row["event_type"]),
                    "",
                ),
                currency=str(row["currency"]),
                original_amount_minor=original_amount,
                settled_amount_minor=settled_amount,
                remaining_amount_minor=remaining_amount,
                status=_resolve_status(
                    original_amount=original_amount,
                    remaining_amount=remaining_amount,
                ),
                due_date=due_date,
                due_date_source=due_date_source,
                aging_bucket=_aging_bucket(due_date=due_date, as_of=as_of),
                trace_refs={
                    "recognition_event_ids": [str(row["event_id"])],
                    "settlement_event_ids": [str(item["event_id"]) for item in settlement_rows],
                    "allocation_group_ids": sorted(_allocation_group_ids(settlement_rows)),
                    "bank_transaction_ids": sorted(_bank_transaction_ids(settlement_rows)),
                },
            )
        )
    return sorted(items, key=lambda item: item.source_line_id)


def _posted_events_for_ticket(
    connection: Connection,
    *,
    company_id: str,
    approval_ticket_id: str,
    event_types: set[str],
) -> list[Mapping[str, Any]]:
    rows = connection.execute(
        select(accounting_events).where(
            accounting_events.c.company_id == company_id,
            accounting_events.c.event_type.in_(event_types),
            accounting_events.c.status == "posted",
        )
    ).mappings().all()
    return [row for row in rows if _event_mentions_ticket(row, approval_ticket_id)]


def _settled_amounts_by_source_line(
    connection: Connection,
    *,
    company_id: str,
    approval_ticket_id: str,
    settlement_rows: list[Mapping[str, Any]],
) -> dict[str, int]:
    group_ids = _allocation_group_ids(settlement_rows)
    if not group_ids:
        return {}
    rows = connection.execute(
        select(reconciliation_allocations).where(
            reconciliation_allocations.c.company_id == company_id,
            reconciliation_allocations.c.allocation_group_id.in_(group_ids),
            reconciliation_allocations.c.status == "confirmed",
        )
    ).mappings().all()
    settled: dict[str, int] = {}
    for row in rows:
        if _allocation_ticket_id(row) != approval_ticket_id:
            continue
        source_line_id = str(row.get("source_line_id") or approval_ticket_id)
        settled[source_line_id] = settled.get(source_line_id, 0) + abs(
            int(row["allocated_amount_minor"])
        )
    return settled


def _event_mentions_ticket(row: Mapping[str, Any], approval_ticket_id: str) -> bool:
    payload = _payload(row)
    if payload.get("ticket_id") == approval_ticket_id:
        return True
    ticket_ids = payload.get("ticket_ids")
    return isinstance(ticket_ids, list) and approval_ticket_id in {str(item) for item in ticket_ids}


def _payload(row: Mapping[str, Any]) -> Mapping[str, Any]:
    payload = row.get("payload_json")
    return payload if isinstance(payload, Mapping) else {}


def _allocation_group_ids(rows: list[Mapping[str, Any]]) -> set[str]:
    group_ids: set[str] = set()
    for row in rows:
        payload = _payload(row)
        if payload.get("allocation_group_id") is not None:
            group_ids.add(str(payload["allocation_group_id"]))
        value = payload.get("allocation_group_ids")
        if isinstance(value, list):
            group_ids.update(str(item) for item in value if item not in (None, ""))
    return group_ids


def _bank_transaction_ids(rows: list[Mapping[str, Any]]) -> set[str]:
    transaction_ids: set[str] = set()
    for row in rows:
        payload = _payload(row)
        if payload.get("transaction_id") is not None:
            transaction_ids.add(str(payload["transaction_id"]))
        value = payload.get("bank_transaction_ids")
        if isinstance(value, list):
            transaction_ids.update(str(item) for item in value if item not in (None, ""))
    return transaction_ids


def _allocation_ticket_id(row: Mapping[str, Any]) -> str | None:
    return _nullable_str(row.get("approval_ticket_id")) or _nullable_str(
        row.get("source_object_id")
    )


def _resolve_due_date(
    approval_row: Mapping[str, Any],
    recognition_row: Mapping[str, Any],
) -> tuple[datetime, str]:
    for field_name, source_name in (
        ("expected_date", "approval_expected_date"),
        ("due_date", "approval_due_date"),
    ):
        value = approval_row.get(field_name)
        if isinstance(value, datetime):
            return _ensure_aware(value), source_name
    value = recognition_row.get("accounting_date")
    if isinstance(value, datetime):
        return _ensure_aware(value), "recognition_accounting_date"
    return datetime.now(UTC), "projection_time"


def _resolve_status(*, original_amount: int, remaining_amount: int) -> str:
    if remaining_amount == 0:
        return "settled"
    if remaining_amount == original_amount:
        return "open"
    return "partially_settled"


def _aging_bucket(*, due_date: datetime, as_of: datetime) -> str:
    days = (_ensure_aware(as_of) - _ensure_aware(due_date)).days
    if days < 0:
        return "not_due"
    if days <= 30:
        return "0_30"
    if days <= 60:
        return "31_60"
    if days <= 90:
        return "61_90"
    return "over_90"


def _ensure_aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _nullable_str(value: object) -> str | None:
    if value in (None, ""):
        return None
    return str(value)
