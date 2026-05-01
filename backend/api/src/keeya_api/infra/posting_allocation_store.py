"""Posting 专用的 reconciliation allocation 查询。

本模块只放 posting 链路需要的轻量查询，避免继续把职责追加到已经偏大的
`posting_store.py`。它读取的是 PRD09/16 的金额级清账真相：
`reconciliation_allocations`，不会自行推导新的匹配关系。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.engine import Connection, RowMapping

from migrations.schema import approval_tickets, reconciliation_allocations


def list_confirmed_allocations_for_approval(
    connection: Connection,
    *,
    company_id: str,
    approval_ticket_id: str,
) -> list[RowMapping]:
    """读取某张审批单已确认的清账分摊。

    中文注释：
    历史种子里 `source_object_type` 可能出现 `payment` 等审批语义别名；
    posting 真正需要校验的是 `source_object_id` 是否能回到当前公司的
    `approval_tickets.id`。因此这里不硬过滤 source_object_type，避免旧数据
    无法进入新的 allocation-aware posting 链路。
    """

    return list(
        connection.execute(
            select(reconciliation_allocations).where(
                reconciliation_allocations.c.company_id == company_id,
                reconciliation_allocations.c.source_object_id == approval_ticket_id,
                reconciliation_allocations.c.status == "confirmed",
            )
        )
        .mappings()
        .all()
    )


def list_approval_tickets_for_transaction(
    connection: Connection,
    *,
    company_id: str,
    transaction_id: str,
) -> list[RowMapping]:
    """按银行流水读取相关审批单，返回多行而不是 one-or-none。

    中文注释：
    一笔银行流水可能清多张审批单，所以鉴权和 posting 都不能再使用
    `matched_transaction_id -> 单审批单` 的旧假设。查询顺序先看 allocation
    真相，再兼容尚未分摊化的旧 `matched_transaction_id` 字段。
    """

    allocation_rows = list(
        connection.execute(
            select(approval_tickets)
            .select_from(
                approval_tickets.join(
                    reconciliation_allocations,
                    reconciliation_allocations.c.source_object_id == approval_tickets.c.id,
                )
            )
            .where(
                approval_tickets.c.company_id == company_id,
                reconciliation_allocations.c.company_id == company_id,
                reconciliation_allocations.c.bank_transaction_id == transaction_id,
                reconciliation_allocations.c.status != "cancelled",
            )
            .order_by(approval_tickets.c.id.asc())
        )
        .mappings()
        .all()
    )
    matched_rows = list(
        connection.execute(
            select(approval_tickets)
            .where(
                approval_tickets.c.company_id == company_id,
                approval_tickets.c.matched_transaction_id == transaction_id,
            )
            .order_by(approval_tickets.c.id.asc())
        )
        .mappings()
        .all()
    )
    return _dedupe_rows_by_id([*allocation_rows, *matched_rows])


def _dedupe_rows_by_id(rows: list[RowMapping]) -> list[RowMapping]:
    """按审批单 ID 去重，同时保留 SQL 返回顺序。"""

    deduped: list[RowMapping] = []
    seen: set[str] = set()
    for row in rows:
        row_id = str(row["id"])
        if row_id in seen:
            continue
        seen.add(row_id)
        deduped.append(row)
    return deduped
