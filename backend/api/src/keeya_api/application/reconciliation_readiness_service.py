"""PRD09 / PRD16 accounting readiness 与费用时效策略服务。

AI 拆分将“分类完成、allocation 已确认、清账类科目已匹配”的后置 backstop
集中在这里，防止自动匹配或人工分摊遗漏时直接进入会计事件。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy.engine import RowMapping

from keeya_api.constants.classification import (
    DIRECT_EXPENSE_CODE_PREFIXES,
    EXPENSE_POLICY_NEAR_DEADLINE_DAYS,
    EXPENSE_POLICY_REASON_NEAR_DEADLINE,
    EXPENSE_POLICY_REASON_OVERDUE,
    EXPENSE_POLICY_THRESHOLDS_DAYS,
    EXPENSE_POLICY_TICKET_TYPES,
    SETTLEMENT_REQUIRED_CODES,
)
from keeya_api.infra.approval_workflow_store import get_consumable_approval_invoice
from keeya_api.infra.classification_store import (
    get_transaction,
    list_approvals_by_transaction,
    list_confirmed_allocations_for_transaction,
)
from keeya_domain import AccountingEventReadinessStatus, ClassificationStatus, ReconciliationStatus


def evaluate_accounting_event_readiness(
    *,
    company_id: str,
    transaction_id: str,
    pcg_code: str | None,
    classification_status: str,
    reconciliation_status: str | None,
) -> tuple[AccountingEventReadinessStatus, list[str]]:
    """评估交易能否进入会计事件。

    readiness 是 PRD09/16 的桥接 backstop：只有分类已定稿、必要的 allocation 已确认、
    且需要清账语境的科目已经 matched，才允许进入后续会计事件或正式记账链路。
    """

    if classification_status in {
        ClassificationStatus.PENDING.value,
        ClassificationStatus.CLASSIFICATION_FAILED.value,
    }:
        # 人工修正尚未完成时，一律阻断入账；这里不能因为已有 pcg_code 就放行。
        return (
            AccountingEventReadinessStatus.BLOCKED_MANUAL_REVIEW,
            ["classification_not_finalized"],
        )

    approvals = list_approvals_by_transaction(company_id, transaction_id)
    if approvals:
        transaction_row = get_transaction(company_id, transaction_id)
        transaction_mapping = (
            _mapping_to_dict(transaction_row) if transaction_row is not None else None
        )
        confirmed_allocations = list_confirmed_allocations_for_transaction(
            company_id, transaction_id
        )
        reason_codes: list[str] = []
        for approval_row in approvals:
            invoice_row_raw = get_consumable_approval_invoice(company_id, approval_row)
            invoice_row = (
                _mapping_to_dict(invoice_row_raw)
                if invoice_row_raw is not None
                else None
            )
            policy_status, policy_warning = _evaluate_expense_policy(
                approval_row=_mapping_to_dict(approval_row),
                invoice_row=invoice_row,
                transaction_rows=[transaction_mapping] if transaction_mapping is not None else [],
            )
            if policy_status == "overdue" and not _has_policy_override(confirmed_allocations):
                # 报销超期但没有人工 override 时，readiness 必须卡在人工复核，
                # 防止流程从“候选可见”直接滑进正式会计事件。
                return (
                    AccountingEventReadinessStatus.BLOCKED_MANUAL_REVIEW,
                    [EXPENSE_POLICY_REASON_OVERDUE],
                )
            if policy_warning is not None and policy_warning not in reason_codes:
                reason_codes.append(policy_warning)
        if not confirmed_allocations:
            # 有审批单关联但 allocation 仍未确认时，不允许仅靠 matched_transaction_id
            # 或历史痕迹提前进入会计事件。
            return (
                AccountingEventReadinessStatus.PENDING_ALLOCATION_CONFIRMATION,
                ["confirmed_allocation_required", *reason_codes],
            )
        return (
            AccountingEventReadinessStatus.READY_FOR_ACCOUNTING_EVENT,
            reason_codes,
        )

    if pcg_code is None:
        return (
            AccountingEventReadinessStatus.PENDING_CLASSIFICATION,
            ["pcg_code_missing"],
        )

    if (
        pcg_code in SETTLEMENT_REQUIRED_CODES
        and reconciliation_status != ReconciliationStatus.MATCHED.value
    ):
        # 往来/清账类科目必须先补齐对账上下文；这是“先对账后分类”在 readiness 阶段的
        # 最后一层 backstop，防止有人跳过匹配直接记账。
        return (
            AccountingEventReadinessStatus.PENDING_RECONCILIATION,
            ["settlement_context_required"],
        )

    if any(pcg_code.startswith(prefix) for prefix in DIRECT_EXPENSE_CODE_PREFIXES):
        return (
            AccountingEventReadinessStatus.READY_FOR_ACCOUNTING_EVENT,
            [],
        )

    return (
        AccountingEventReadinessStatus.READY_FOR_ACCOUNTING_EVENT,
        [],
    )


def _evaluate_expense_policy(
    *,
    approval_row: Mapping[str, Any],
    invoice_row: Mapping[str, Any] | None,
    transaction_rows: Sequence[Mapping[str, Any]],
) -> tuple[str, str | None]:
    """评估报销/垫付类审批单是否触发时效策略。

    这一步不会直接拒绝写库，而是把“超期”“临近截止”等信号转成 allocation 状态与
    readiness reason code，交给后续人工 override 收口。
    """

    ticket_type = str(approval_row["ticket_type"])
    if ticket_type not in EXPENSE_POLICY_TICKET_TYPES:
        return "not_applicable", None
    amount_minor = (
        int(invoice_row["invoice_amount_minor"])
        if invoice_row and invoice_row.get("invoice_amount_minor")
        else int(approval_row["amount_minor"])
    )
    document_date = invoice_row.get("invoice_date") if invoice_row is not None else None
    if not isinstance(document_date, datetime):
        document_date = transaction_rows[0].get("booked_at") if transaction_rows else None
    processing_date = None
    for transaction_row in transaction_rows:
        booked_at = transaction_row.get("booked_at")
        if isinstance(booked_at, datetime):
            processing_date = booked_at
            break
    if not isinstance(processing_date, datetime):
        expected_date = approval_row.get("expected_date") or approval_row.get("due_date")
        if isinstance(expected_date, datetime):
            processing_date = expected_date
    if not isinstance(document_date, datetime) or not isinstance(processing_date, datetime):
        return "within_policy", None
    threshold_days = _expense_policy_threshold_days(amount_minor)
    elapsed_days = (processing_date.date() - document_date.date()).days
    if elapsed_days > threshold_days:
        return "overdue", EXPENSE_POLICY_REASON_OVERDUE
    if threshold_days - elapsed_days < EXPENSE_POLICY_NEAR_DEADLINE_DAYS:
        return "near_deadline", EXPENSE_POLICY_REASON_NEAR_DEADLINE
    return "within_policy", None


def _expense_policy_threshold_days(amount_minor: int) -> int:
    amount_abs_minor = abs(amount_minor)
    for ceiling_minor, threshold_days in EXPENSE_POLICY_THRESHOLDS_DAYS:
        if amount_abs_minor <= ceiling_minor:
            return threshold_days
    return 365


def _has_policy_override(
    allocations: Sequence[Mapping[str, Any] | RowMapping],
) -> bool:
    for allocation in allocations:
        evidence = allocation.get("match_evidence_json")
        if isinstance(evidence, dict) and bool(evidence.get("policy_override")):
            return True
    return False


def _mapping_to_dict(
    row: Mapping[str, Any] | RowMapping | None,
) -> dict[str, Any]:
    return {} if row is None else dict(row)
