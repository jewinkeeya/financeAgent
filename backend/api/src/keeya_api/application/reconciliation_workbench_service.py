"""Reconciliation 工作台 read model。

本模块把 `approval_transaction_matches` 行整理成前端可直接展示的工作台响应。
它只做读模型投影，不推进匹配、不确认分摊，也不把交易列表重新包装成
对账列表。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel
from sqlalchemy.engine import RowMapping

from keeya_api.infra.classification_store import (
    list_reconciliation_workbench_rows,
    list_reconciliation_workbench_summary_rows,
)
from keeya_contracts.auth import AuthContext


class ReconciliationWorkbenchApproval(BaseModel):
    id: str
    ticket_type: str
    status: str
    amount_minor: int
    currency: str
    counterparty_name: str | None = None
    expected_date: datetime | None = None
    due_date: datetime | None = None
    external_reference: str | None = None
    reconciliation_status: str | None = None


class ReconciliationWorkbenchTransaction(BaseModel):
    id: str
    booked_at: datetime
    amount_minor: int
    currency: str
    counterparty_name: str | None = None
    description: str | None = None
    bank_reference: str | None = None
    reconciliation_status: str


class ReconciliationWorkbenchAllocation(BaseModel):
    allocation_group_id: str | None = None
    status: str | None = None
    allocated_amount_minor: int
    currency: str | None = None
    line_count: int


class ReconciliationWorkbenchItem(BaseModel):
    match_id: str
    approval_ticket_id: str | None = None
    transaction_id: str | None = None
    batch_id: str | None = None
    match_status: str
    reconciliation_status: str
    score: float | None = None
    match_confidence: str | None = None
    match_source: str | None = None
    candidate_rank: int | None = None
    collision_group_key: str | None = None
    notes: str | None = None
    created_at: datetime
    updated_at: datetime
    approval: ReconciliationWorkbenchApproval | None = None
    transaction: ReconciliationWorkbenchTransaction | None = None
    allocation: ReconciliationWorkbenchAllocation | None = None


class ReconciliationWorkbenchSummary(BaseModel):
    total: int
    needs_action: int
    partial: int
    missing_approval: int
    matched: int


class ReconciliationWorkbenchResponse(BaseModel):
    company_id: str
    items: list[ReconciliationWorkbenchItem]
    page: int
    page_size: int
    summary: ReconciliationWorkbenchSummary
    total: int


def list_reconciliation_workbench(
    *,
    auth_context: AuthContext,
    status: str | None,
    page: int,
    page_size: int,
) -> ReconciliationWorkbenchResponse:
    """读取当前企业的 Reconciliation 工作台。

    中文注释：
    - 上游 router 已经完成 `reconciliation.run` 和 company scope 鉴权；
    - 本函数只按 `approval_transaction_matches` 读取正式匹配候选；
    - 前端据此进入 transaction detail 的人工分摊抽屉或 approval detail；
    - 浏览器不计算匹配关系。
    """

    safe_page = max(page, 1)
    safe_page_size = min(max(page_size, 1), 100)
    rows, total = list_reconciliation_workbench_rows(
        auth_context.company_id,
        status=status,
        offset=(safe_page - 1) * safe_page_size,
        limit=safe_page_size,
    )
    summary_rows = list_reconciliation_workbench_summary_rows(auth_context.company_id)
    return ReconciliationWorkbenchResponse(
        company_id=auth_context.company_id,
        items=[_build_workbench_item(row) for row in rows],
        page=safe_page,
        page_size=safe_page_size,
        summary=_build_workbench_summary(summary_rows),
        total=total,
    )


def _build_workbench_summary(rows: list[RowMapping]) -> ReconciliationWorkbenchSummary:
    """把全局状态分布转换为前端统计卡 read model。

    中文注释：
    - `total` 来自未筛选的 `approval_transaction_matches` 行数；
    - `needs_action` 采用“非 Matched 均需人工关注”的产品口径；
    - 只把当前页面显式展示的状态拆成独立计数，其他异常状态仍会进入
      `needs_action`，避免被误认为已完成。
    """

    summary = ReconciliationWorkbenchSummary(
        matched=0,
        missing_approval=0,
        needs_action=0,
        partial=0,
        total=0,
    )
    for row in rows:
        row_count = _optional_int(row["row_count"]) or 0
        normalized_status = _normalize_reconciliation_status(row["reconciliation_status"])
        summary.total += row_count
        if normalized_status == "matched":
            summary.matched += row_count
        else:
            summary.needs_action += row_count
        if normalized_status == "partial_match":
            summary.partial += row_count
        if normalized_status == "missing_approval":
            summary.missing_approval += row_count
    return summary


def _build_workbench_item(row: RowMapping) -> ReconciliationWorkbenchItem:
    """把 store 行投影为稳定的工作台 item。"""

    return ReconciliationWorkbenchItem(
        match_id=str(row["match_id"]),
        approval_ticket_id=_optional_str(row["match_approval_ticket_id"]),
        transaction_id=_optional_str(row["match_transaction_id"]),
        batch_id=_optional_str(row["batch_id"]),
        match_status=str(row["match_status"]),
        reconciliation_status=str(row["match_reconciliation_status"]),
        score=_optional_float(row["score"]),
        match_confidence=_optional_str(row["match_confidence"]),
        match_source=_optional_str(row["match_source"]),
        candidate_rank=_optional_int(row["candidate_rank"]),
        collision_group_key=_optional_str(row["collision_group_key"]),
        notes=_optional_str(row["notes"]),
        created_at=row["match_created_at"],
        updated_at=row["match_updated_at"],
        approval=_build_approval(row),
        transaction=_build_transaction(row),
        allocation=_build_allocation(row),
    )


def _build_approval(row: RowMapping) -> ReconciliationWorkbenchApproval | None:
    if row["approval_id"] is None:
        return None
    return ReconciliationWorkbenchApproval(
        id=str(row["approval_id"]),
        ticket_type=str(row["approval_ticket_type"]),
        status=str(row["approval_status"]),
        amount_minor=int(row["approval_amount_minor"]),
        currency=str(row["approval_currency"]),
        counterparty_name=_optional_str(row["approval_counterparty_name"]),
        expected_date=row["approval_expected_date"],
        due_date=row["approval_due_date"],
        external_reference=_optional_str(row["approval_external_reference"]),
        reconciliation_status=_optional_str(row["approval_reconciliation_status"]),
    )


def _build_transaction(row: RowMapping) -> ReconciliationWorkbenchTransaction | None:
    if row["transaction_id_value"] is None:
        return None
    return ReconciliationWorkbenchTransaction(
        id=str(row["transaction_id_value"]),
        booked_at=row["transaction_booked_at"],
        amount_minor=int(row["transaction_amount_minor"]),
        currency=str(row["transaction_currency"]),
        counterparty_name=_optional_str(row["transaction_counterparty_name"]),
        description=_optional_str(row["transaction_description"]),
        bank_reference=_optional_str(row["transaction_bank_reference"]),
        reconciliation_status=str(row["transaction_reconciliation_status"]),
    )


def _build_allocation(row: RowMapping) -> ReconciliationWorkbenchAllocation | None:
    line_count = _optional_int(row["allocation_line_count"]) or 0
    if line_count <= 0:
        return None
    return ReconciliationWorkbenchAllocation(
        allocation_group_id=_optional_str(row["allocation_group_id"]),
        status=_optional_str(row["allocation_status"]),
        allocated_amount_minor=_optional_int(row["allocation_amount_minor"]) or 0,
        currency=_optional_str(row["allocation_currency"]),
        line_count=line_count,
    )


def _optional_str(value: object) -> str | None:
    return None if value is None else str(value)


def _optional_int(value: object) -> int | None:
    return None if value is None else int(value)


def _optional_float(value: object) -> float | None:
    return None if value is None else float(value)


def _normalize_reconciliation_status(value: object) -> str:
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
