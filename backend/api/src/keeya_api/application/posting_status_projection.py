"""Posting bridge 状态推导。

本模块只处理 approval posting bridge 的状态聚合，不写数据库。拆出来是为了让
`accounting_event_service.py` 保持在源码行数硬阈值内，同时集中说明 partial /
posted 的金额判断口径。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from keeya_domain import AccountingEventStatus, ApprovalPostingStatus


def resolve_link_status(
    event_rows: Sequence[Mapping[str, Any]],
    *,
    settlement_amount_minor: int | None = None,
) -> ApprovalPostingStatus:
    """按事件状态与审批相关 settlement 金额推导 bridge 状态。

    AI 编辑注释：
    settlement event 可能覆盖同一个 allocation group 内的多张审批单，因此 link
    状态不能无条件使用 settlement event 的整笔金额。调用方传入
    `settlement_amount_minor` 时，表示已经按当前审批单过滤过 allocation 金额。
    """

    statuses = {str(row["status"]) for row in event_rows}
    if statuses and statuses == {AccountingEventStatus.POSTED.value}:
        recognition_amount = _sum_event_amounts(event_rows, kind="recognition")
        settlement_amount = (
            settlement_amount_minor
            if settlement_amount_minor is not None
            else _sum_event_amounts(event_rows, kind="settlement")
        )
        if recognition_amount > 0 and settlement_amount < recognition_amount:
            return ApprovalPostingStatus.PARTIALLY_POSTED
        return ApprovalPostingStatus.POSTED
    if AccountingEventStatus.POSTED.value in statuses:
        return ApprovalPostingStatus.PARTIALLY_POSTED
    if statuses:
        return ApprovalPostingStatus.PENDING_POSTING
    return ApprovalPostingStatus.NOT_STARTED


def sum_allocated_amounts(allocation_rows: Sequence[Mapping[str, Any]]) -> int:
    """汇总已确认 allocation 金额，单位 minor。"""

    return sum(abs(int(row["allocated_amount_minor"])) for row in allocation_rows)


def _sum_event_amounts(event_rows: Sequence[Mapping[str, Any]], *, kind: str) -> int:
    total = 0
    for row in event_rows:
        event_type = str(row["event_type"])
        is_matching_kind = (
            "recognition" in event_type
            if kind == "recognition"
            else ("settlement" in event_type or "collection" in event_type)
        )
        if is_matching_kind:
            total += abs(int(row["amount_minor"]))
    return total
