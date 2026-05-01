"""Posting Flow read model.

本模块只服务 `/api/posting/flow` 只读页面，不触发 prepare/run posting，也不写入
审批、对账、会计事件或总账表。它把 PRD09.04/09.05/16 的展示口径收口在
application 层，避免 API handler 堆叠业务查询。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha1
from typing import Any

from fastapi import HTTPException
from sqlalchemy import bindparam, or_, select, text
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.open_item_projection import (
    OpenAccountItemProjection,
)
from keeya_api.infra.database import get_engine
from keeya_contracts.auth import AuthContext
from migrations.schema import (
    accounting_events,
    approval_action_logs,
    approval_posting_links,
    approval_tickets,
    reconciliation_allocations,
)

POSTING_FLOW_STATUSES: tuple[str, ...] = (
    "not_started",
    "draft",
    "pending_posting",
    "partially_posted",
    "posted",
    "reversed",
)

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
_TERMINAL_APPROVAL_ACTIONS = {"approval.approve", "approval.reject"}
_CLEARING_PCG_BY_RECOGNITION = {
    "employee_reimbursement_recognition": "4671",
    "expense_recognition": "401",
    "revenue_recognition": "411",
}

@dataclass(frozen=True)
class _PostingFlowBatchContext:
    """Posting Flow 列表页的批量查询上下文。"""

    recognition_by_ticket: Mapping[str, list[Mapping[str, Any]]]
    settlement_by_ticket: Mapping[str, list[Mapping[str, Any]]]
    allocation_by_ticket: Mapping[str, list[Mapping[str, Any]]]
    journal_by_event_id: Mapping[str, list[Mapping[str, Any]]]
    open_items_by_ticket: Mapping[str, list[OpenAccountItemProjection]]
    reversed_by_ticket: Mapping[str, list[Mapping[str, Any]]]


@dataclass(frozen=True)
class _JournalEntryColumnProfile:
    """journal_entries 的轻量列映射。"""

    id_column: str
    source_event_id_column: str
    posting_batch_id_column: str | None
    source_event_id_is_integer: bool


def _stable_bigint(value: object) -> int:
    """把字符串业务键映射成 posting runtime 可比较的稳定 BIGINT。"""

    normalized = str(value)
    if normalized.isdigit():
        return int(normalized)
    digest = sha1(normalized.encode("utf-8"), usedforsecurity=False).digest()
    candidate = int.from_bytes(digest[:8], "big") & ((1 << 63) - 1)
    return candidate or 1


def _load_journal_entry_column_profile(
    connection: Connection,
) -> _JournalEntryColumnProfile | None:
    cache_key = "posting_flow_journal_entry_column_profile"
    cached = connection.info.get(cache_key)
    if cached is not None:
        return cached
    columns = _load_journal_entry_columns(connection)
    if not columns:
        connection.info[cache_key] = None
        return None
    id_column = "id" if "id" in columns else "entry_id" if "entry_id" in columns else None
    source_event_id_column = "source_event_id" if "source_event_id" in columns else None
    posting_batch_id_column = (
        "posting_batch_id"
        if "posting_batch_id" in columns
        else "batch_id"
        if "batch_id" in columns
        else None
    )
    if id_column is None or source_event_id_column is None:
        connection.info[cache_key] = None
        return None
    profile = _JournalEntryColumnProfile(
        id_column=id_column,
        source_event_id_column=source_event_id_column,
        posting_batch_id_column=posting_batch_id_column,
        source_event_id_is_integer=_column_type_is_integer(columns[source_event_id_column]),
    )
    connection.info[cache_key] = profile
    return profile


def _load_journal_entry_columns(connection: Connection) -> dict[str, str]:
    if connection.dialect.name == "sqlite":
        rows = connection.exec_driver_sql("PRAGMA table_info(journal_entries)").mappings().all()
        return {str(row["name"]): str(row["type"]).lower() for row in rows}
    if connection.dialect.name == "postgresql":
        rows = (
            connection.execute(
                text(
                    """
                    SELECT
                        attname AS column_name,
                        pg_catalog.format_type(atttypid, atttypmod) AS data_type
                    FROM pg_catalog.pg_attribute
                    WHERE attrelid = 'journal_entries'::regclass
                      AND attnum > 0
                      AND NOT attisdropped
                    """
                )
            )
            .mappings()
            .all()
        )
        return {str(row["column_name"]): str(row["data_type"]).lower() for row in rows}
    rows = (
        connection.execute(
            text(
                """
                SELECT column_name, data_type
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'journal_entries'
                """
            )
        )
        .mappings()
        .all()
    )
    return {str(row["column_name"]): str(row["data_type"]).lower() for row in rows}


def _column_type_is_integer(type_name: str) -> bool:
    normalized = type_name.lower()
    return any(token in normalized for token in ("bigint", "integer", "smallint", "int8", "int4"))


def _quote_identifier(connection: Connection, identifier: str) -> str:
    return connection.dialect.identifier_preparer.quote(identifier)


def list_posting_flow(
    *,
    auth_context: AuthContext,
    page: int,
    page_size: int,
    status: str | None = None,
) -> dict[str, object]:
    """返回当前 company 下可见审批单的 Posting Flow 列表。"""

    _assert_valid_status(status)
    with get_engine().begin() as connection:
        rows = _load_visible_approval_rows(connection, company_id=auth_context.company_id)
        filtered_rows = [
            row for row in rows if status is None or _posting_status_from_row(row) == status
        ]
        total = len(filtered_rows)
        offset = (page - 1) * page_size
        page_rows = filtered_rows[offset : offset + page_size]
        batch_context = _load_posting_flow_batch_context(
            connection,
            company_id=auth_context.company_id,
            approval_rows=page_rows,
        )
        records = [
            _build_flow_record(
                connection,
                company_id=auth_context.company_id,
                approval_row=row,
                include_detail=False,
                batch_context=batch_context,
            )
            for row in page_rows
        ]
    return {
        "company_id": auth_context.company_id,
        "page": page,
        "page_size": page_size,
        "total": total,
        "items": records,
        "summary": _count_by_posting_status_for_rows(rows),
    }


def get_posting_flow_detail(
    *,
    auth_context: AuthContext,
    ticket_id: str,
) -> dict[str, object]:
    """返回单张审批单的 Posting Flow 详情；不可见对象统一伪装为 404。"""

    with get_engine().begin() as connection:
        row = _load_visible_approval_row(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        if row is None:
            raise HTTPException(status_code=404, detail="posting flow ticket not found")
        batch_context = _load_posting_flow_batch_context(
            connection,
            company_id=auth_context.company_id,
            approval_rows=[row],
        )
        return _build_flow_record(
            connection,
            company_id=auth_context.company_id,
            approval_row=row,
            include_detail=True,
            batch_context=batch_context,
        )


def _load_visible_approval_rows(
    connection: Connection,
    *,
    company_id: str,
) -> list[RowMapping]:
    rows = list(
        connection.execute(_approval_flow_statement(company_id=company_id)).mappings().all()
    )
    terminal_actions = _latest_terminal_actions(
        connection,
        company_id=company_id,
        ticket_ids=[str(row["ticket_id"]) for row in rows if row["approval_status"] == "closed"],
    )
    # AI 编辑注释：Posting Flow 的主对象是“已进入财务链路的审批单”。
    # `closed` 本身只代表审批流程归档，不能直接推断为通过；因此这里必须回看最新
    # 终态 action，并且只接受 approval.approve，避免 closed rejected 被列表或详情泄露。
    return [
        row
        for row in rows
        if row["approval_status"] == "approved"
        or terminal_actions.get(str(row["ticket_id"])) == "approval.approve"
    ]


def _load_visible_approval_row(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
) -> RowMapping | None:
    row = (
        connection.execute(
            _approval_flow_statement(company_id=company_id).where(
                approval_tickets.c.id == ticket_id
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    if row["approval_status"] == "approved":
        return row
    if row["approval_status"] != "closed":
        return None
    terminal_action = _latest_terminal_actions(
        connection,
        company_id=company_id,
        ticket_ids=[ticket_id],
    ).get(ticket_id)
    return row if terminal_action == "approval.approve" else None


def _approval_flow_statement(*, company_id: str):
    # AI 编辑注释：所有入口都先以 approval_tickets.company_id 收敛租户，再按
    # company/ticket/ticket_type 外连 posting link。canonical posting status 只来自
    # link.posting_status；缺失 link 统一在读模型中解释为 not_started，不做旧字段 fallback。
    return (
        select(
            approval_tickets.c.id.label("ticket_id"),
            approval_tickets.c.company_id,
            approval_tickets.c.ticket_type,
            approval_tickets.c.source_doc_id,
            approval_tickets.c.status.label("approval_status"),
            approval_tickets.c.current_node,
            approval_tickets.c.amount_minor,
            approval_tickets.c.currency,
            approval_tickets.c.counterparty_name,
            approval_tickets.c.expected_date,
            approval_tickets.c.due_date,
            approval_tickets.c.external_reference,
            approval_tickets.c.reconciliation_status,
            approval_tickets.c.created_at,
            approval_tickets.c.updated_at,
            approval_posting_links.c.id.label("posting_link_id"),
            approval_posting_links.c.approval_display_ref,
            approval_posting_links.c.payment_execution_ref,
            approval_posting_links.c.payment_export_batch_no,
            approval_posting_links.c.bank_reference_json,
            approval_posting_links.c.posting_status,
            approval_posting_links.c.posting_refs_json,
            approval_posting_links.c.last_posted_at,
        )
        .select_from(
            approval_tickets.outerjoin(
                approval_posting_links,
                (approval_posting_links.c.company_id == approval_tickets.c.company_id)
                & (approval_posting_links.c.ticket_id == approval_tickets.c.id)
                & (approval_posting_links.c.ticket_type == approval_tickets.c.ticket_type),
            )
        )
        .where(
            approval_tickets.c.company_id == company_id,
            approval_tickets.c.status.in_(("approved", "closed")),
        )
        .order_by(approval_tickets.c.updated_at.desc(), approval_tickets.c.id.asc())
    )


def _load_posting_flow_batch_context(
    connection: Connection,
    *,
    company_id: str,
    approval_rows: Sequence[Mapping[str, Any]],
) -> _PostingFlowBatchContext:
    ticket_ids = [str(row["ticket_id"]) for row in approval_rows]
    if not ticket_ids:
        return _PostingFlowBatchContext(
            recognition_by_ticket={},
            settlement_by_ticket={},
            allocation_by_ticket={},
            journal_by_event_id={},
            open_items_by_ticket={},
            reversed_by_ticket={},
        )

    events_by_ticket = _load_accounting_events_by_ticket(
        connection,
        company_id=company_id,
        ticket_ids=ticket_ids,
    )
    recognition_by_ticket = {
        ticket_id: [
            row
            for row in events_by_ticket.get(ticket_id, [])
            if row["status"] == "posted" and row["event_type"] in _RECOGNITION_EVENT_TYPES
        ]
        for ticket_id in ticket_ids
    }
    settlement_by_ticket = {
        ticket_id: [
            row
            for row in events_by_ticket.get(ticket_id, [])
            if row["status"] == "posted" and row["event_type"] in _SETTLEMENT_EVENT_TYPES
        ]
        for ticket_id in ticket_ids
    }
    reversed_by_ticket = {
        ticket_id: [
            row
            for row in events_by_ticket.get(ticket_id, [])
            if row["status"] == "reversed"
            and row["event_type"] in _RECOGNITION_EVENT_TYPES | _SETTLEMENT_EVENT_TYPES
        ]
        for ticket_id in ticket_ids
    }
    allocation_by_ticket = _load_confirmed_allocations_by_ticket(
        connection,
        company_id=company_id,
        ticket_ids=ticket_ids,
    )
    event_ids = [
        str(row["event_id"])
        for rows in [*recognition_by_ticket.values(), *settlement_by_ticket.values()]
        for row in rows
    ]
    journal_by_event_id = _load_posted_journal_entries_by_event_id(
        connection,
        company_id=company_id,
        event_ids=event_ids,
    )
    open_items_by_ticket = _project_open_items_for_approvals(
        approval_rows=approval_rows,
        recognition_by_ticket=recognition_by_ticket,
        settlement_by_ticket=settlement_by_ticket,
        allocation_by_ticket=allocation_by_ticket,
    )
    return _PostingFlowBatchContext(
        recognition_by_ticket=recognition_by_ticket,
        settlement_by_ticket=settlement_by_ticket,
        allocation_by_ticket=allocation_by_ticket,
        journal_by_event_id=journal_by_event_id,
        open_items_by_ticket=open_items_by_ticket,
        reversed_by_ticket=reversed_by_ticket,
    )


def _load_accounting_events_by_ticket(
    connection: Connection,
    *,
    company_id: str,
    ticket_ids: Sequence[str],
) -> dict[str, list[Mapping[str, Any]]]:
    ticket_id_set = set(ticket_ids)
    rows = (
        connection.execute(
            select(
                accounting_events.c.event_id,
                accounting_events.c.company_id,
                accounting_events.c.event_type,
                accounting_events.c.source_type,
                accounting_events.c.source_id,
                accounting_events.c.accounting_date,
                accounting_events.c.amount_minor,
                accounting_events.c.currency,
                accounting_events.c.status,
                accounting_events.c.payload_json,
                accounting_events.c.updated_at,
            ).where(
                accounting_events.c.company_id == company_id,
                accounting_events.c.event_type.in_(
                    _RECOGNITION_EVENT_TYPES | _SETTLEMENT_EVENT_TYPES
                ),
                accounting_events.c.status.in_(("posted", "reversed")),
            )
        )
        .mappings()
        .all()
    )
    grouped: dict[str, list[Mapping[str, Any]]] = {ticket_id: [] for ticket_id in ticket_ids}
    # AI 编辑注释：accounting_events 当前只把审批单关系放在 payload_json 中；
    # 这里一次性批量读取候选事件后按 payload 显式 ticket_id/ticket_ids 分组，避免
    # 每张审批单重新扫描 events，同时继续禁止仅凭 source_id 猜测事件归属。
    for row in rows:
        for ticket_id in _event_ticket_ids(row) & ticket_id_set:
            grouped[ticket_id].append(row)
    return grouped


def _load_confirmed_allocations_by_ticket(
    connection: Connection,
    *,
    company_id: str,
    ticket_ids: Sequence[str],
) -> dict[str, list[Mapping[str, Any]]]:
    ticket_id_set = set(ticket_ids)
    rows = (
        connection.execute(
            select(
                reconciliation_allocations.c.id,
                reconciliation_allocations.c.allocation_group_id,
                reconciliation_allocations.c.source_object_type,
                reconciliation_allocations.c.source_object_id,
                reconciliation_allocations.c.source_line_id,
                reconciliation_allocations.c.approval_ticket_id,
                reconciliation_allocations.c.bank_transaction_id,
                reconciliation_allocations.c.allocated_amount_minor,
                reconciliation_allocations.c.currency,
                reconciliation_allocations.c.status,
                reconciliation_allocations.c.confirmed_at,
            )
            .where(
                reconciliation_allocations.c.company_id == company_id,
                reconciliation_allocations.c.status == "confirmed",
                or_(
                    reconciliation_allocations.c.approval_ticket_id.in_(ticket_ids),
                    reconciliation_allocations.c.source_object_id.in_(ticket_ids),
                ),
            )
            .order_by(
                reconciliation_allocations.c.confirmed_at.desc(),
                reconciliation_allocations.c.id.asc(),
            )
        )
        .mappings()
        .all()
    )
    grouped: dict[str, list[Mapping[str, Any]]] = {ticket_id: [] for ticket_id in ticket_ids}
    # AI 编辑注释：allocation 是清账金额真相，只按当前 ticket 自身归组；
    # 同一个 allocation_group 内其他审批单不会被串入本 ticket 的 settled/open item。
    for row in rows:
        ticket_id = _allocation_ticket_id(row)
        if ticket_id in ticket_id_set:
            grouped[ticket_id].append(row)
    return grouped


def _load_posted_journal_entries_by_event_id(
    connection: Connection,
    *,
    company_id: str,
    event_ids: Sequence[str],
) -> dict[str, list[Mapping[str, Any]]]:
    if not event_ids:
        return {}
    profile = _load_journal_entry_column_profile(connection)
    if profile is None:
        return {}
    serialized_to_event_id = {}
    for event_id in event_ids:
        serialized = _stable_bigint(event_id) if profile.source_event_id_is_integer else event_id
        serialized_to_event_id[serialized] = event_id
    quoted_id_column = _quote_identifier(connection, profile.id_column)
    quoted_source_event_id_column = _quote_identifier(
        connection,
        profile.source_event_id_column,
    )
    quoted_posting_batch_expression = (
        f"{_quote_identifier(connection, profile.posting_batch_id_column)} AS posting_batch_id"
        if profile.posting_batch_id_column is not None
        else "NULL AS posting_batch_id"
    )
    # AI 编辑注释：不能再用 `Table(..., autoload_with=...)` 做完整反射。
    # PostgreSQL catalog 反射会产生大量 information_schema 查询，是点击 Posting Flow
    # 首屏慢的主要来源之一；这里只读取凭证头需要的固定字段，并按少量列名差异投影。
    statement = text(
        f"""
        SELECT
            {quoted_id_column} AS id,
            company_id,
            {quoted_source_event_id_column} AS source_event_id,
            {quoted_posting_batch_expression},
            entry_no,
            entry_date,
            entry_type,
            status,
            currency,
            description,
            posted_at,
            created_at,
            updated_at
        FROM journal_entries
        WHERE company_id = :company_id
          AND {quoted_source_event_id_column} IN :event_ids
          AND status = 'posted'
        """
    ).bindparams(bindparam("event_ids", expanding=True))
    rows = (
        connection.execute(
            statement,
            {
                "company_id": company_id,
                "event_ids": list(serialized_to_event_id.keys()),
            },
        )
        .mappings()
        .all()
    )
    grouped: dict[str, list[Mapping[str, Any]]] = {event_id: [] for event_id in event_ids}
    for row in rows:
        canonical_event_id = serialized_to_event_id.get(row["source_event_id"])
        if canonical_event_id is None:
            continue
        row_payload = dict(row)
        row_payload["source_event_id"] = canonical_event_id
        grouped[canonical_event_id].append(row_payload)
    return grouped


def _project_open_items_for_approvals(
    *,
    approval_rows: Sequence[Mapping[str, Any]],
    recognition_by_ticket: Mapping[str, list[Mapping[str, Any]]],
    settlement_by_ticket: Mapping[str, list[Mapping[str, Any]]],
    allocation_by_ticket: Mapping[str, list[Mapping[str, Any]]],
) -> dict[str, list[OpenAccountItemProjection]]:
    as_of = datetime.now(UTC)
    projected: dict[str, list[OpenAccountItemProjection]] = {}
    for approval_row in approval_rows:
        ticket_id = str(approval_row["ticket_id"])
        settlement_rows = settlement_by_ticket.get(ticket_id, [])
        allocation_rows = allocation_by_ticket.get(ticket_id, [])
        allocation_group_ids = _allocation_group_ids_from_events(settlement_rows)
        settled_by_source_line: dict[str, int] = {}
        for allocation_row in allocation_rows:
            if str(allocation_row["allocation_group_id"]) not in allocation_group_ids:
                continue
            source_line_id = str(allocation_row.get("source_line_id") or ticket_id)
            settled_by_source_line[source_line_id] = settled_by_source_line.get(
                source_line_id,
                0,
            ) + abs(int(allocation_row["allocated_amount_minor"]))

        items: list[OpenAccountItemProjection] = []
        for recognition_row in recognition_by_ticket.get(ticket_id, []):
            payload = _mapping_or_empty(recognition_row.get("payload_json"))
            source_line_id = str(payload.get("source_line_id") or ticket_id)
            original_amount = abs(int(recognition_row["amount_minor"]))
            settled_amount = settled_by_source_line.get(source_line_id, 0)
            remaining_amount = original_amount - settled_amount
            if remaining_amount < 0:
                raise ValueError(
                    "open item remaining amount is negative for "
                    f"{ticket_id}/{source_line_id}"
                )
            due_date, due_date_source = _resolve_open_item_due_date(
                approval_row,
                recognition_row,
            )
            items.append(
                OpenAccountItemProjection(
                    company_id=str(approval_row["company_id"]),
                    approval_ticket_id=ticket_id,
                    source_line_id=source_line_id,
                    clearing_pcg_code=_CLEARING_PCG_BY_RECOGNITION.get(
                        str(recognition_row["event_type"]),
                        "",
                    ),
                    currency=str(recognition_row["currency"]),
                    original_amount_minor=original_amount,
                    settled_amount_minor=settled_amount,
                    remaining_amount_minor=remaining_amount,
                    status=_resolve_projected_open_item_status(
                        original_amount=original_amount,
                        remaining_amount=remaining_amount,
                    ),
                    due_date=due_date,
                    due_date_source=due_date_source,
                    aging_bucket=_aging_bucket(due_date=due_date, as_of=as_of),
                    trace_refs={
                        "recognition_event_ids": [str(recognition_row["event_id"])],
                        "settlement_event_ids": [
                            str(row["event_id"]) for row in settlement_rows
                        ],
                        "allocation_group_ids": sorted(allocation_group_ids),
                        "bank_transaction_ids": sorted(
                            _bank_transaction_ids_from_events(settlement_rows)
                        ),
                    },
                )
            )
        projected[ticket_id] = sorted(items, key=lambda item: item.source_line_id)
    return projected


def _build_flow_record(
    connection: Connection,
    *,
    company_id: str,
    approval_row: RowMapping,
    include_detail: bool,
    batch_context: _PostingFlowBatchContext | None = None,
) -> dict[str, object]:
    ticket_id = str(approval_row["ticket_id"])
    if batch_context is None:
        batch_context = _load_posting_flow_batch_context(
            connection,
            company_id=company_id,
            approval_rows=[approval_row],
        )
    recognition_rows = list(batch_context.recognition_by_ticket.get(ticket_id, []))
    settlement_rows = list(batch_context.settlement_by_ticket.get(ticket_id, []))
    allocation_rows = list(batch_context.allocation_by_ticket.get(ticket_id, []))
    journal_rows = [
        journal_row
        for event_row in [*recognition_rows, *settlement_rows]
        for journal_row in batch_context.journal_by_event_id.get(str(event_row["event_id"]), [])
    ]
    open_items = list(batch_context.open_items_by_ticket.get(ticket_id, []))
    reversed_events = list(batch_context.reversed_by_ticket.get(ticket_id, []))

    # AI 编辑注释：这里的聚合只读取 event header、allocation 明细和 journal entry header。
    # 分录借贷行属于总账详情页职责，Posting Flow 只返回 posted entry 级别统计，避免
    # 前端误把 journal_lines 当作本页可编辑或可重算的财务明细来源。
    posting_status = _posting_status_from_row(approval_row)
    recognition_summary = _event_stage_summary(recognition_rows)
    settlement_summary = _event_stage_summary(settlement_rows)
    allocation_summary = _allocation_stage_summary(allocation_rows)
    open_item_summary = _open_item_stage_summary(open_items)
    journal_summary = _journal_stage_summary(journal_rows)
    report_readiness_summary = _report_readiness_stage_summary(
        journal_rows=journal_rows,
        open_items=open_items,
        reversed_events=reversed_events,
    )
    record: dict[str, object] = {
        "ticket_id": ticket_id,
        "company_id": company_id,
        "counterparty_name": approval_row["counterparty_name"],
        "status": posting_status,
        "updated_at": approval_row["updated_at"],
        "approval": _approval_payload(approval_row),
        "recognition_summary": recognition_summary,
        "settlement_summary": settlement_summary,
        "allocation_summary": allocation_summary,
        "open_item_summary": open_item_summary,
        "journal_summary": journal_summary,
        "report_readiness_summary": report_readiness_summary,
        "posting_link": _posting_link_payload(approval_row),
        "warnings": _warning_payload(reversed_events),
    }
    if include_detail:
        record["recognition"] = _event_summary(recognition_rows)
        record["settlement"] = _event_summary(settlement_rows)
        record["reconciliation"] = _allocation_summary(allocation_rows)
        record["open_item"] = _open_item_summary(open_items)
        record["journal"] = _journal_summary(journal_rows)
        record["timeline"] = {
            "approval": [_approval_timeline_payload(approval_row)],
            "recognition": [_event_timeline_payload(row) for row in recognition_rows],
            "settlement": [_event_timeline_payload(row) for row in settlement_rows],
            "allocation": [_allocation_timeline_payload(row) for row in allocation_rows],
            "open_item": [_open_item_timeline_payload(item) for item in open_items],
            "journal": [_journal_timeline_payload(row) for row in journal_rows],
            "report_readiness": [_summary_timeline_payload(report_readiness_summary)],
        }
    return record


def _latest_terminal_actions(
    connection: Connection,
    *,
    company_id: str,
    ticket_ids: list[str],
) -> dict[str, str]:
    if not ticket_ids:
        return {}
    rows = (
        connection.execute(
            select(
                approval_action_logs.c.ticket_id,
                approval_action_logs.c.action,
            )
            .where(
                approval_action_logs.c.company_id == company_id,
                approval_action_logs.c.ticket_id.in_(ticket_ids),
                approval_action_logs.c.action.in_(_TERMINAL_APPROVAL_ACTIONS),
            )
            .order_by(
                approval_action_logs.c.ticket_id.asc(),
                approval_action_logs.c.acted_at.desc(),
                approval_action_logs.c.id.desc(),
            )
        )
        .mappings()
        .all()
    )
    latest: dict[str, str] = {}
    for row in rows:
        ticket_id = str(row["ticket_id"])
        if ticket_id not in latest:
            latest[ticket_id] = str(row["action"])
    return latest


def _approval_payload(row: RowMapping) -> dict[str, object]:
    return {
        "status": row["approval_status"],
        "ticket_type": row["ticket_type"],
        "approved_at": row["updated_at"],
        "current_node": row["current_node"],
        "amount_minor": row["amount_minor"],
        "currency": row["currency"],
        "source_doc_id": row["source_doc_id"],
        "external_reference": row["external_reference"],
        "expected_date": row["expected_date"],
        "due_date": row["due_date"],
        "reconciliation_status": row["reconciliation_status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _posting_link_payload(row: RowMapping) -> dict[str, object]:
    return {
        "id": row["posting_link_id"],
        "approval_display_ref": row["approval_display_ref"],
        "payment_execution_ref": row["payment_execution_ref"],
        "payment_export_batch_no": row["payment_export_batch_no"],
        "bank_reference": _mapping_or_empty(row["bank_reference_json"]),
        "posting_refs": _mapping_or_empty(row["posting_refs_json"]),
        "last_posted_at": row["last_posted_at"],
    }


def _event_stage_summary(rows: list[RowMapping]) -> dict[str, object]:
    latest = _latest_datetime([row.get("updated_at") for row in rows])
    return {
        "status": "posted" if rows else "not_started",
        "count": len(rows),
        "latest_at": latest,
        "label": None,
    }


def _allocation_stage_summary(rows: list[RowMapping]) -> dict[str, object]:
    latest = _latest_datetime([row.get("confirmed_at") for row in rows])
    return {
        "status": "confirmed" if rows else "not_started",
        "count": len(rows),
        "latest_at": latest,
        "label": None,
    }


def _open_item_stage_summary(items: list[OpenAccountItemProjection]) -> dict[str, object]:
    return {
        "status": _resolve_open_item_status(items),
        "count": len(items),
        "latest_at": None,
        "label": None,
    }


def _journal_stage_summary(rows: list[RowMapping]) -> dict[str, object]:
    latest = _latest_datetime([row.get("posted_at") or row.get("entry_date") for row in rows])
    return {
        "status": "posted" if rows else "not_started",
        "count": len(rows),
        "latest_at": latest,
        "label": None,
    }


def _report_readiness_stage_summary(
    *,
    journal_rows: list[RowMapping],
    open_items: list[OpenAccountItemProjection],
    reversed_events: list[RowMapping],
) -> dict[str, object]:
    # AI 编辑注释：报表准备度只做只读提示，不替代 close/report gate。
    # 这里最多表达 operating preview 的风险状态；不能因为有 journal entry 就宣称
    # statutory ready，也不能由前端根据 open item 自行拼出“已完成”结论。
    open_item_status = _resolve_open_item_status(open_items)
    if reversed_events:
        status = "review_required"
    elif not journal_rows or open_item_status in {"open", "partially_settled"}:
        status = "blocked"
    else:
        status = "ready"
    return {
        "status": status,
        "count": len(journal_rows),
        "latest_at": _latest_datetime(
            [row.get("posted_at") or row.get("entry_date") for row in journal_rows]
        ),
        "label": None,
    }


def _event_summary(rows: list[RowMapping]) -> dict[str, object]:
    latest = _latest_datetime([row.get("updated_at") for row in rows])
    return {
        "posted_event_count": len(rows),
        "posted_amount_minor": sum(abs(int(row["amount_minor"])) for row in rows),
        "currency": _first_currency(rows),
        "latest_posted_at": latest,
        "event_ids": [str(row["event_id"]) for row in rows],
    }


def _allocation_summary(rows: list[RowMapping]) -> dict[str, object]:
    latest = _latest_datetime([row.get("confirmed_at") for row in rows])
    return {
        "confirmed_allocation_count": len(rows),
        "confirmed_amount_minor": sum(abs(int(row["allocated_amount_minor"])) for row in rows),
        "currency": _first_currency(rows),
        "latest_confirmed_at": latest,
        "allocation_group_ids": sorted(
            {str(row["allocation_group_id"]) for row in rows if row["allocation_group_id"]}
        ),
        "bank_transaction_ids": sorted(
            {str(row["bank_transaction_id"]) for row in rows if row["bank_transaction_id"]}
        ),
    }


def _journal_summary(rows: list[RowMapping]) -> dict[str, object]:
    return {
        "posted_entry_count": len(rows),
        "latest_posted_at": _latest_datetime(
            [row.get("posted_at") or row.get("entry_date") for row in rows]
        ),
        "source_event_ids": sorted({str(row["source_event_id"]) for row in rows}),
    }


def _open_item_summary(items: list[OpenAccountItemProjection]) -> dict[str, object]:
    original_amount = sum(item.original_amount_minor for item in items)
    settled_amount = sum(item.settled_amount_minor for item in items)
    remaining_amount = sum(item.remaining_amount_minor for item in items)
    return {
        "status": _resolve_open_item_status(items),
        "item_count": len(items),
        "original_amount_minor": original_amount,
        "settled_amount_minor": settled_amount,
        "remaining_amount_minor": remaining_amount,
        "currency": items[0].currency if items else None,
        "aging_buckets": sorted({item.aging_bucket for item in items}),
    }


def _resolve_open_item_status(items: list[OpenAccountItemProjection]) -> str:
    if not items:
        return "not_started"
    if all(item.status == "settled" for item in items):
        return "settled"
    if any(item.status == "partially_settled" for item in items):
        return "partially_settled"
    if any(item.settled_amount_minor > 0 for item in items):
        return "partially_settled"
    return "open"


def _warning_payload(reversed_events: list[RowMapping]) -> list[dict[str, object]]:
    if not reversed_events:
        return []
    return [
        {
            "code": "reversed_accounting_event",
            "event_id": row["event_id"],
            "event_type": row["event_type"],
            "message": "A related accounting event was reversed and needs finance review.",
        }
        for row in reversed_events
    ]


def _posting_status_from_row(row: Mapping[str, Any]) -> str:
    return str(row.get("posting_status") or "not_started")


def _event_ticket_ids(row: Mapping[str, Any]) -> set[str]:
    payload = _mapping_or_empty(row.get("payload_json"))
    ticket_ids: set[str] = set()
    if payload.get("ticket_id") not in (None, ""):
        ticket_ids.add(str(payload["ticket_id"]))
    value = payload.get("ticket_ids")
    if isinstance(value, list):
        ticket_ids.update(str(item) for item in value if item not in (None, ""))
    return ticket_ids


def _allocation_group_ids_from_events(rows: Sequence[Mapping[str, Any]]) -> set[str]:
    group_ids: set[str] = set()
    for row in rows:
        payload = _mapping_or_empty(row.get("payload_json"))
        if payload.get("allocation_group_id") not in (None, ""):
            group_ids.add(str(payload["allocation_group_id"]))
        value = payload.get("allocation_group_ids")
        if isinstance(value, list):
            group_ids.update(str(item) for item in value if item not in (None, ""))
    return group_ids


def _bank_transaction_ids_from_events(rows: Sequence[Mapping[str, Any]]) -> set[str]:
    transaction_ids: set[str] = set()
    for row in rows:
        payload = _mapping_or_empty(row.get("payload_json"))
        if payload.get("transaction_id") not in (None, ""):
            transaction_ids.add(str(payload["transaction_id"]))
        value = payload.get("bank_transaction_ids")
        if isinstance(value, list):
            transaction_ids.update(str(item) for item in value if item not in (None, ""))
    return transaction_ids


def _allocation_ticket_id(row: Mapping[str, Any]) -> str | None:
    for field_name in ("approval_ticket_id", "source_object_id"):
        value = row.get(field_name)
        if value not in (None, ""):
            return str(value)
    return None


def _resolve_open_item_due_date(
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


def _resolve_projected_open_item_status(
    *,
    original_amount: int,
    remaining_amount: int,
) -> str:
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


def _approval_timeline_payload(row: RowMapping) -> dict[str, object]:
    return {
        "status": row["approval_status"],
        "label": "approval",
        "happened_at": row["updated_at"],
        "description": _timeline_description(row["external_reference"]),
    }


def _event_timeline_payload(row: RowMapping) -> dict[str, object]:
    return {
        "status": row["status"],
        "label": row["event_type"],
        "happened_at": row["accounting_date"],
        "description": _timeline_description(row["event_id"]),
    }


def _allocation_timeline_payload(row: RowMapping) -> dict[str, object]:
    return {
        "status": row["status"],
        "label": row["allocation_group_id"],
        "happened_at": row["confirmed_at"],
        "description": _timeline_description(row["bank_transaction_id"]),
    }


def _open_item_timeline_payload(item: OpenAccountItemProjection) -> dict[str, object]:
    return {
        "status": item.status,
        "label": item.source_line_id,
        "happened_at": item.due_date,
        "description": _timeline_description(item.aging_bucket),
    }


def _journal_timeline_payload(row: RowMapping) -> dict[str, object]:
    return {
        "status": row["status"],
        "label": row["entry_no"],
        "happened_at": row.get("posted_at") or row["entry_date"],
        "description": _timeline_description(row["id"]),
    }


def _summary_timeline_payload(summary: Mapping[str, object]) -> dict[str, object]:
    return {
        "status": summary.get("status"),
        "label": summary.get("status"),
        "happened_at": summary.get("latest_at"),
        "description": None,
    }


def _timeline_description(value: object) -> str | None:
    # AI 编辑注释：timeline.description 是前端直接渲染的 trace 文案边界。
    # PostgreSQL 运行库中的 accounting event / journal entry id 可能是 BIGINT，
    # 但 API payload 不能把 number 泄漏给前端 formatter；这里统一收敛为 string/null。
    if value is None:
        return None
    return str(value)


def _event_trace_payload(row: RowMapping) -> dict[str, object]:
    return {
        "event_id": row["event_id"],
        "event_type": row["event_type"],
        "status": row["status"],
        "amount_minor": row["amount_minor"],
        "currency": row["currency"],
        "accounting_date": row["accounting_date"],
        "source_type": row["source_type"],
        "source_id": row["source_id"],
        "payload": _mapping_or_empty(row["payload_json"]),
    }


def _allocation_trace_payload(row: RowMapping) -> dict[str, object]:
    return {
        "id": row["id"],
        "allocation_group_id": row["allocation_group_id"],
        "source_object_type": row["source_object_type"],
        "source_object_id": row["source_object_id"],
        "source_line_id": row["source_line_id"],
        "approval_ticket_id": row["approval_ticket_id"],
        "bank_transaction_id": row["bank_transaction_id"],
        "allocated_amount_minor": row["allocated_amount_minor"],
        "currency": row["currency"],
        "status": row["status"],
        "confirmed_at": row["confirmed_at"],
    }


def _open_item_payload(item: OpenAccountItemProjection) -> dict[str, object]:
    return {
        "approval_ticket_id": item.approval_ticket_id,
        "source_line_id": item.source_line_id,
        "clearing_pcg_code": item.clearing_pcg_code,
        "currency": item.currency,
        "original_amount_minor": item.original_amount_minor,
        "settled_amount_minor": item.settled_amount_minor,
        "remaining_amount_minor": item.remaining_amount_minor,
        "status": item.status,
        "due_date": item.due_date,
        "due_date_source": item.due_date_source,
        "aging_bucket": item.aging_bucket,
        "trace_refs": item.trace_refs,
    }


def _count_by_posting_status_for_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {status: 0 for status in POSTING_FLOW_STATUSES}
    for row in rows:
        posting_status = _posting_status_from_row(row)
        counts[posting_status] = counts.get(posting_status, 0) + 1
    counts["total"] = len(rows)
    return counts


def _assert_valid_status(status: str | None) -> None:
    if status is not None and status not in POSTING_FLOW_STATUSES:
        raise HTTPException(status_code=422, detail="invalid posting flow status")


def _mapping_or_empty(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _latest_datetime(values: list[object]) -> datetime | None:
    dates = [value for value in values if isinstance(value, datetime)]
    return max(dates) if dates else None


def _first_currency(rows: list[RowMapping]) -> str | None:
    for row in rows:
        value = row.get("currency")
        if value:
            return str(value)
    return None
