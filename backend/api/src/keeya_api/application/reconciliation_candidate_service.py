"""PRD09 对账候选筛选与评分服务。

AI 拆分将候选组合搜索、金额/日期/引用评分和收支方向校验集中在这里。
这些 helper 只产生候选证据，不直接写 match/allocation 真相，避免低可信候选绕过人工分摊。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from itertools import combinations
from typing import Any

from sqlalchemy.engine import RowMapping

from keeya_api.constants.classification import (
    AMOUNT_TOLERANCE_MINOR,
    EXACT_REFERENCE_SCORE,
    HIGH_CONFIDENCE_SCORE,
    INBOUND_TICKET_TYPES,
    OUTBOUND_TICKET_TYPES,
)
from keeya_api.infra.approval_workflow_store import get_consumable_approval_invoice
from keeya_api.utils.text import contains_normalized_keyword, normalize_text
from keeya_domain import AllocationDirection


def _find_many_approvals_to_one_transaction(
    *,
    approvals: Sequence[Mapping[str, Any]],
    candidate_transactions: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """寻找多审批单对应单笔流水的组合匹配。"""

    matches: list[dict[str, Any]] = []
    remaining_approvals = [_mapping_to_dict(row) for row in approvals]
    for transaction_row in candidate_transactions:
        transaction_mapping = _mapping_to_dict(transaction_row)
        compatible_approvals: list[dict[str, Any]] = []
        for approval_row in remaining_approvals:
            invoice_row_raw = get_consumable_approval_invoice(
                str(approval_row["company_id"]),
                approval_row,
            )
            invoice_row = _mapping_to_dict(invoice_row_raw) if invoice_row_raw is not None else None
            support_score = _score_transaction_candidate(
                approval_row=approval_row,
                invoice_row=invoice_row,
                transaction_row=transaction_mapping,
                skip_amount_check=True,
            )[0]
            if support_score is None:
                continue
            compatible_approvals.append(approval_row)
        if len(compatible_approvals) < 2:
            continue
        combo = _pick_best_approval_combo_for_transaction(
            compatible_approvals,
            transaction_mapping,
        )
        if combo is None:
            continue
        for approval_row in combo["approvals"]:
            remaining_approvals = [
                candidate
                for candidate in remaining_approvals
                if str(candidate["id"]) != str(approval_row["id"])
            ]
        matches.append(
            {
                "transaction": transaction_mapping,
                "approvals": combo["approvals"],
                "score": combo["score"],
            }
        )
    return matches


def _pick_best_approval_combo_for_transaction(
    approvals: Sequence[Mapping[str, Any]],
    transaction_row: Mapping[str, Any],
) -> dict[str, Any] | None:
    """在兼容审批单里选择最优组合。

    当前只尝试 2-3 张审批单的组合，既满足当前 PRD 范围，也避免组合爆炸把自动匹配
    变成不可解释的搜索黑盒。
    """

    best_match: dict[str, Any] | None = None
    for combo_size in range(2, min(len(approvals), 3) + 1):
        for combo in combinations(approvals, combo_size):
            amount_total = sum(int(row["amount_minor"]) for row in combo)
            if (
                abs(abs(int(transaction_row["amount_minor"])) - amount_total)
                > AMOUNT_TOLERANCE_MINOR
            ):
                continue
            score = 80.0 + float(combo_size)
            if best_match is None or score > float(best_match["score"]):
                best_match = {
                    "approvals": [_mapping_to_dict(row) for row in combo],
                    "score": score,
                }
    return best_match


def _has_multiple_single_candidates(
    *,
    approval_row: Mapping[str, Any],
    invoice_row: Mapping[str, Any] | None,
    candidate_transactions: Sequence[Mapping[str, Any]],
    excluded_transaction_ids: set[str],
) -> bool:
    """判断是否存在并列的一对一候选。"""

    candidates: list[tuple[float, str]] = []
    for transaction_row in candidate_transactions:
        transaction_mapping = _mapping_to_dict(transaction_row)
        if str(transaction_mapping["id"]) in excluded_transaction_ids:
            continue
        score, _ = _score_transaction_candidate(
            approval_row=approval_row,
            invoice_row=invoice_row,
            transaction_row=transaction_mapping,
        )
        if score is None:
            continue
        candidates.append((float(score), str(transaction_mapping["id"])))
    if len(candidates) < 2:
        return False
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return candidates[0][0] == candidates[1][0]


def _pick_best_single_transaction(
    *,
    approval_row: Mapping[str, Any],
    invoice_row: Mapping[str, Any] | None,
    candidate_transactions: Sequence[Mapping[str, Any]],
    excluded_transaction_ids: set[str],
) -> dict[str, Any] | None:
    """选择单审批单场景下的最佳流水候选。"""

    candidates: list[dict[str, Any]] = []
    for transaction_row in candidate_transactions:
        transaction_mapping = _mapping_to_dict(transaction_row)
        if str(transaction_mapping["id"]) in excluded_transaction_ids:
            continue
        score, match_source = _score_transaction_candidate(
            approval_row=approval_row,
            invoice_row=invoice_row,
            transaction_row=transaction_mapping,
        )
        if score is None:
            continue
        candidates.append(
            {
                "transactions": [transaction_mapping],
                "score": float(score),
                "match_source": match_source,
            }
        )
    if not candidates:
        return None
    candidates.sort(
        key=lambda item: (
            -float(item["score"]),
            _isoformat(item["transactions"][0]["booked_at"]),
            str(item["transactions"][0]["id"]),
        )
    )
    return candidates[0]


def _score_transaction_candidate(
    *,
    approval_row: Mapping[str, Any],
    invoice_row: Mapping[str, Any] | None,
    transaction_row: Mapping[str, Any],
    skip_amount_check: bool = False,
) -> tuple[float | None, str]:
    """为自动对账候选打分。

    评分只服务于自动匹配门槛，不用于替代人工判断；金额、日期、引用锚点与方向任一
    关键约束不满足时直接返回 `None`，而不是继续累积分数。
    """

    amount_diff = abs(abs(int(transaction_row["amount_minor"])) - int(approval_row["amount_minor"]))
    if not skip_amount_check and amount_diff > AMOUNT_TOLERANCE_MINOR:
        return None, "amount_out_of_tolerance"

    expected_date = approval_row.get("expected_date") or approval_row.get("due_date")
    booked_at = transaction_row.get("booked_at")
    if isinstance(expected_date, datetime) and isinstance(booked_at, datetime):
        if booked_at < expected_date - timedelta(days=15) or booked_at > expected_date + timedelta(
            days=30
        ):
            return None, "date_out_of_window"

    anchors = [
        _nullable_str(approval_row.get("external_reference")),
        _nullable_str(approval_row.get("source_doc_id")),
    ]
    if invoice_row is not None:
        anchors.extend(
            [
                _nullable_str(invoice_row.get("invoice_number")),
                _nullable_str(invoice_row.get("supplier_name")),
            ]
        )
    searchable_fields = [
        _nullable_str(transaction_row.get("bank_reference")),
        _nullable_str(transaction_row.get("description")),
        _nullable_str(transaction_row.get("counterparty_name")),
    ]
    if any(
        anchor and any(contains_normalized_keyword(field, anchor) for field in searchable_fields)
        for anchor in anchors
    ):
        return EXACT_REFERENCE_SCORE, "evidence_reference"

    score = 40.0
    match_source = "scoring"
    if isinstance(expected_date, datetime) and isinstance(booked_at, datetime):
        date_diff = abs((booked_at.date() - expected_date.date()).days)
        if date_diff <= 3:
            score += 20.0
        elif date_diff <= 15:
            score += 10.0
        elif date_diff <= 30:
            score += 5.0
    approval_counterparty = _nullable_str(approval_row.get("counterparty_name"))
    if approval_counterparty:
        normalized_tx_counterparty = normalize_text(
            _nullable_str(transaction_row.get("counterparty_name"))
        )
        normalized_approval_counterparty = normalize_text(approval_counterparty)
        if normalized_tx_counterparty == normalized_approval_counterparty:
            score += 20.0
        elif normalized_approval_counterparty and (
            normalized_approval_counterparty in normalized_tx_counterparty
            or normalized_tx_counterparty in normalized_approval_counterparty
        ):
            score += 10.0
    if _direction_matches(approval_row, transaction_row):
        score += 5.0
    if score < HIGH_CONFIDENCE_SCORE:
        return None, match_source
    return score, match_source


def _direction_matches(
    approval_row: Mapping[str, Any],
    transaction_row: Mapping[str, Any],
) -> bool:
    amount_minor = int(transaction_row["amount_minor"])
    ticket_type = str(approval_row["ticket_type"])
    if ticket_type in OUTBOUND_TICKET_TYPES:
        return amount_minor < 0
    if ticket_type in INBOUND_TICKET_TYPES:
        return amount_minor > 0
    return True


def _resolve_allocation_direction(transaction_row: Mapping[str, Any]) -> str:
    return (
        AllocationDirection.OUTBOUND.value
        if int(transaction_row["amount_minor"]) < 0
        else AllocationDirection.INBOUND.value
    )


def _mapping_to_dict(
    row: Mapping[str, Any] | RowMapping | None,
) -> dict[str, Any]:
    return {} if row is None else dict(row)


def _nullable_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


def _isoformat(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)
