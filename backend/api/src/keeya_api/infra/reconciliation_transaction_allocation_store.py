"""Transaction-scoped manual reconciliation allocation read helpers.

本模块只服务流水详情页的单流水手工 allocation 抽屉。复杂 N:N / N:1
通用写入仍由既有 `reconciliation_manual_adjust_service` 承接，避免把 scoped
drawer 的约束反向污染通用 allocation group 语义。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import and_, case, exists, func, or_, select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.constants.classification import INBOUND_TICKET_TYPES, OUTBOUND_TICKET_TYPES
from migrations.schema import (
    approval_action_logs,
    approval_tickets,
    reconciliation_allocations,
    transactions,
)

TRANSACTION_ALLOCATION_GROUP_PREFIX = "allocation-group:manual:"


def build_transaction_allocation_group_id(transaction_id: str) -> str:
    """Return the stable allocation group used by the transaction detail drawer."""

    return f"{TRANSACTION_ALLOCATION_GROUP_PREFIX}{transaction_id}"


def get_transaction_row(
    connection: Connection,
    *,
    company_id: str,
    transaction_id: str,
) -> RowMapping | None:
    """读取当前公司下的单笔流水，供 scoped draft/write 做同一 truth source 校验。"""

    return (
        connection.execute(
            select(transactions).where(
                transactions.c.company_id == company_id,
                transactions.c.id == transaction_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def get_approval_ticket_row(
    connection: Connection,
    *,
    company_id: str,
    approval_ticket_id: str,
) -> RowMapping | None:
    return (
        connection.execute(
            select(approval_tickets).where(
                approval_tickets.c.company_id == company_id,
                approval_tickets.c.id == approval_ticket_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def list_active_transaction_allocations(
    connection: Connection,
    *,
    company_id: str,
    transaction_id: str,
) -> list[RowMapping]:
    """读取当前流水所有未取消 allocation lines，作为 drawer 初始 list。"""

    return list(
        connection.execute(
            select(reconciliation_allocations)
            .where(
                reconciliation_allocations.c.company_id == company_id,
                reconciliation_allocations.c.bank_transaction_id == transaction_id,
                reconciliation_allocations.c.status != "cancelled",
            )
            .order_by(
                reconciliation_allocations.c.created_at.asc(),
                reconciliation_allocations.c.id.asc(),
            )
        )
        .mappings()
        .all()
    )


def list_transaction_allocation_candidates(
    connection: Connection,
    *,
    company_id: str,
    transaction_amount_minor: int,
) -> list[RowMapping]:
    """列出可追加到当前流水的审批单候选。

    候选必须由后端按 approved / closed-approved 与 active allocation truth 过滤，
    前端抽屉只能消费这个 read model，不能自行从通用 approvals 列表裁剪。
    """

    terminal_decisions = _terminal_decisions_subquery(company_id)
    active_allocation_exists = exists().where(
        reconciliation_allocations.c.company_id == company_id,
        reconciliation_allocations.c.source_object_type == "approval_ticket",
        reconciliation_allocations.c.source_object_id == approval_tickets.c.id,
        reconciliation_allocations.c.status != "cancelled",
    )
    statement = (
        select(
            approval_tickets,
            terminal_decisions.c.terminal_decision,
        )
        .outerjoin(
            terminal_decisions,
            and_(
                terminal_decisions.c.ticket_id == approval_tickets.c.id,
                terminal_decisions.c.decision_rank == 1,
            ),
        )
        .where(
            approval_tickets.c.company_id == company_id,
            _approval_is_closed_or_approved(terminal_decisions.c.terminal_decision),
            approval_tickets.c.ticket_type.in_(_ticket_types_for_transaction(transaction_amount_minor)),
            ~active_allocation_exists,
        )
        .order_by(approval_tickets.c.updated_at.desc(), approval_tickets.c.id.asc())
    )
    return list(connection.execute(statement).mappings().all())


def list_active_allocations_for_approval_ids(
    connection: Connection,
    *,
    company_id: str,
    approval_ticket_ids: Iterable[str],
) -> list[RowMapping]:
    approval_ids = sorted({approval_id for approval_id in approval_ticket_ids if approval_id})
    if not approval_ids:
        return []
    return list(
        connection.execute(
            select(reconciliation_allocations).where(
                reconciliation_allocations.c.company_id == company_id,
                reconciliation_allocations.c.source_object_type == "approval_ticket",
                reconciliation_allocations.c.source_object_id.in_(approval_ids),
                reconciliation_allocations.c.status != "cancelled",
            )
        )
        .mappings()
        .all()
    )


def get_approval_terminal_decision(
    connection: Connection,
    *,
    company_id: str,
    approval_ticket_id: str,
) -> str | None:
    terminal_decisions = _terminal_decisions_subquery(company_id)
    return (
        connection.execute(
            select(terminal_decisions.c.terminal_decision).where(
                terminal_decisions.c.ticket_id == approval_ticket_id,
                terminal_decisions.c.decision_rank == 1,
            )
        )
        .scalars()
        .one_or_none()
    )


def cancel_transaction_allocations_outside_submission(
    connection: Connection,
    *,
    company_id: str,
    transaction_id: str,
    allocation_group_id: str,
    keep_pairs: set[tuple[str, str]],
    keep_line_keys: set[tuple[str, str, str]] | None = None,
) -> list[RowMapping]:
    """取消当前流水抽屉提交后不应继续 active 的 allocation rows。

    scoped drawer 以 path transaction 为唯一编辑边界：提交为空时取消当前流水全部 active
    lines；提交非空时只保留本次派生 group 下的 submitted pairs，并把旧 group 或被移除
    pair 的行取消，避免同一流水详情继续展示被删除的旧关系。
    """

    existing_rows = list_active_transaction_allocations(
        connection,
        company_id=company_id,
        transaction_id=transaction_id,
    )
    cancelled_rows: list[RowMapping] = []
    for row in existing_rows:
        pair = (str(row["source_object_id"]), str(row["bank_transaction_id"]))
        line_key = (
            str(row["source_object_id"]),
            str(row["bank_transaction_id"]),
            str(row.get("source_line_id") or row["source_object_id"]),
        )
        belongs_to_current_submission = (
            str(row["allocation_group_id"]) == allocation_group_id
            and (line_key in keep_line_keys if keep_line_keys is not None else pair in keep_pairs)
        )
        if belongs_to_current_submission:
            continue
        cancelled_rows.append(row)
        connection.execute(
            update(reconciliation_allocations)
            .where(reconciliation_allocations.c.id == row["id"])
            .values(
                status="cancelled",
                updated_at=datetime.utcnow(),
            )
        )
    return cancelled_rows


def _approval_is_closed_or_approved(terminal_decision_column: object):
    return or_(
        approval_tickets.c.status == "approved",
        and_(
            approval_tickets.c.status == "closed",
            terminal_decision_column == "approved",
        ),
    )


def _terminal_decisions_subquery(company_id: str):
    return (
        select(
            approval_action_logs.c.ticket_id,
            case(
                (approval_action_logs.c.action == "approval.approve", "approved"),
                (approval_action_logs.c.action == "approval.reject", "rejected"),
                else_=None,
            ).label("terminal_decision"),
            func.row_number()
            .over(
                partition_by=approval_action_logs.c.ticket_id,
                order_by=(approval_action_logs.c.acted_at.desc(), approval_action_logs.c.id.desc()),
            )
            .label("decision_rank"),
        )
        .where(
            approval_action_logs.c.company_id == company_id,
            approval_action_logs.c.action.in_(("approval.approve", "approval.reject")),
        )
        .subquery()
    )


def _ticket_types_for_transaction(amount_minor: int) -> tuple[str, ...]:
    if amount_minor < 0:
        return tuple(sorted(OUTBOUND_TICKET_TYPES))
    if amount_minor > 0:
        return tuple(sorted(INBOUND_TICKET_TYPES))
    return tuple(sorted({*OUTBOUND_TICKET_TYPES, *INBOUND_TICKET_TYPES}))
