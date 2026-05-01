"""PRD09 人工对账分摊服务。

本模块承接人工 allocation line 写入、旧 allocation 取消后的两侧真相回刷，以及
最终 reconciliation status 计算。AI 拆分保持手工分摊作为复杂 N:N 对账的正式收口。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.reconciliation_readiness_service import _evaluate_expense_policy
from keeya_api.application.reconciliation_voucher_pcg_memory_service import (
    build_voucher_pcg_rule_writebacks,
    write_voucher_pcg_rule_topics,
)
from keeya_api.constants.classification import AMOUNT_TOLERANCE_MINOR
from keeya_api.infra.approval_workflow_store import get_consumable_approval_invoice
from keeya_api.infra.classification_store import (
    cancel_allocations_not_in_group,
    get_approval_ticket,
    get_pcg_category,
    get_transaction,
    list_active_allocations_for_approval,
    list_active_allocations_for_transaction,
    list_allocations_for_group,
    update_approval_ticket_match,
    update_transaction_reconciliation_status,
    upsert_reconciliation_allocation,
)
from keeya_api.infra.database import get_engine
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ManualReconciliationAllocationRequestContract,
    ManualReconciliationAllocationResponseContract,
    ReconciliationAllocationContract,
)
from keeya_domain import AllocationMatchMode, AllocationStatus, AppRole, ReconciliationStatus


def upsert_manual_reconciliation_allocations(
    *,
    auth_context: AuthContext,
    request: ManualReconciliationAllocationRequestContract,
) -> ManualReconciliationAllocationResponseContract:
    """写入人工分摊结果，并回刷审批单/流水两侧的对账真相。

    手工分摊是复杂对账的正式入口：当自动匹配无法唯一确定、或财务需要拆分/合并金额时，
    只能通过这里显式提交 allocation line。提交后要同步回刷被移除关系的旧真相，防止
    历史 allocation 残留导致审批单或流水继续显示为已匹配。
    """

    _assert_company_scope(auth_context=auth_context, company_id=request.company_id)
    if not request.lines:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="lines required"
        )
    if (
        any(line.apply_pcg_to_future for line in request.lines)
        and "memory.rule_write" not in auth_context.allowed_actions
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="apply_pcg_to_future requires memory.rule_write action",
        )

    approvals_by_id: dict[str, dict[str, Any]] = {}
    transactions_by_id: dict[str, dict[str, Any]] = {}
    for line in request.lines:
        approval_row = get_approval_ticket(request.company_id, line.approval_ticket_id)
        if approval_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"approval ticket not found: {line.approval_ticket_id}",
            )
        transaction_row = get_transaction(request.company_id, line.bank_transaction_id)
        if transaction_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"transaction not found: {line.bank_transaction_id}",
            )
        _assert_manual_allocation_line_pcg(line)
        approvals_by_id[line.approval_ticket_id] = _mapping_to_dict(approval_row)
        transactions_by_id[line.bank_transaction_id] = _mapping_to_dict(transaction_row)

    reconciliation_status = _resolve_manual_reconciliation_status(
        lines=request.lines,
        approvals_by_id=approvals_by_id,
        transactions_by_id=transactions_by_id,
    )

    keep_pairs = {(line.approval_ticket_id, line.bank_transaction_id) for line in request.lines}
    keep_line_keys = {
        (
            line.approval_ticket_id,
            line.bank_transaction_id,
            line.source_line_id or line.approval_ticket_id,
        )
        for line in request.lines
    }
    now = datetime.now(UTC)
    pcg_rule_writebacks = []

    with get_engine().begin() as connection:
        pcg_rule_writebacks = build_voucher_pcg_rule_writebacks(
            connection=connection,
            company_id=request.company_id,
            lines=request.lines,
            approvals_by_id=approvals_by_id,
        )
        cancelled_rows = cancel_allocations_not_in_group(
            connection,
            company_id=request.company_id,
            allocation_group_id=request.allocation_group_id,
            keep_pairs=keep_pairs,
            keep_line_keys=keep_line_keys,
        )
        for line in request.lines:
            approval_mapping = approvals_by_id[line.approval_ticket_id]
            invoice_row_raw = get_consumable_approval_invoice(
                request.company_id,
                approval_mapping,
            )
            invoice_row = _mapping_to_dict(invoice_row_raw) if invoice_row_raw is not None else None
            policy_status, _ = _evaluate_expense_policy(
                approval_row=approval_mapping,
                invoice_row=invoice_row,
                transaction_rows=[transactions_by_id[line.bank_transaction_id]],
            )
            upsert_reconciliation_allocation(
                connection,
                allocation_group_id=request.allocation_group_id,
                company_id=request.company_id,
                source_object_type="approval_ticket",
                source_object_id=line.approval_ticket_id,
                source_line_id=line.source_line_id or line.approval_ticket_id,
                approval_ticket_id=line.approval_ticket_id,
                invoice_id=line.invoice_id,
                source_file_id=line.source_file_id,
                bank_transaction_id=line.bank_transaction_id,
                allocated_amount_minor=line.allocated_amount_minor,
                currency=line.currency,
                allocation_direction=line.allocation_direction.value,
                allocated_pcg_code=line.allocated_pcg_code,
                allocation_basis=(
                    "manual_voucher"
                    if line.invoice_id or line.source_line_id
                    else "manual_approval"
                ),
                match_mode=AllocationMatchMode.MANUAL.value,
                match_evidence_json={
                    "reasoning": request.reasoning,
                    "policy_override": policy_status == "overdue",
                    "source_line_id": line.source_line_id or line.approval_ticket_id,
                    "invoice_id": line.invoice_id,
                    "source_file_id": line.source_file_id,
                    "allocated_pcg_code": line.allocated_pcg_code,
                    "apply_pcg_to_future": line.apply_pcg_to_future,
                },
                confidence=1.0,
                confirmed_by=auth_context.user_id,
                confirmed_at=now,
                status=AllocationStatus.CONFIRMED.value,
            )

        grouped_lines_by_approval = _group_lines_by_approval(request.lines)
        for approval_ticket_id, grouped_lines in grouped_lines_by_approval.items():
            transaction_ids = sorted({line.bank_transaction_id for line in grouped_lines})
            update_approval_ticket_match(
                connection,
                approval_ticket_id=approval_ticket_id,
                matched_transaction_id=transaction_ids[0] if len(transaction_ids) == 1 else None,
                reconciliation_status=reconciliation_status.value,
                match_score=100 if reconciliation_status is ReconciliationStatus.MATCHED else 75,
                match_source="manual_allocation",
            )

        grouped_lines_by_transaction = _group_lines_by_transaction(request.lines)
        for transaction_id in grouped_lines_by_transaction:
            update_transaction_reconciliation_status(
                connection,
                transaction_id=transaction_id,
                reconciliation_status=reconciliation_status.value,
            )

        request_approval_ids = set(approvals_by_id)
        request_transaction_ids = set(transactions_by_id)
        removed_approval_ids = {
            str(row["source_object_id"])
            for row in cancelled_rows
            if str(row["source_object_id"]) not in request_approval_ids
        }
        removed_transaction_ids = {
            str(row["bank_transaction_id"])
            for row in cancelled_rows
            if str(row["bank_transaction_id"]) not in request_transaction_ids
        }
        for approval_ticket_id in removed_approval_ids:
            # 用户删掉旧 line 后，必须把不再属于当前 allocation group 的审批单重新计算真相；
            # 否则它会继续保留“已匹配”假象，破坏后续 readiness。
            _refresh_approval_reconciliation_truth(
                connection=connection,
                company_id=request.company_id,
                approval_ticket_id=approval_ticket_id,
            )
        for transaction_id in removed_transaction_ids:
            # 流水侧同样需要回刷，避免被移除的 allocation 仍让交易显示 matched。
            _refresh_transaction_reconciliation_truth(
                connection=connection,
                company_id=request.company_id,
                transaction_id=transaction_id,
            )

    try:
        write_voucher_pcg_rule_topics(
            auth_context=auth_context,
            writebacks=pcg_rule_writebacks,
            reasoning=request.reasoning,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    allocations = [
        ReconciliationAllocationContract.model_validate(_serialize_allocation_row(row))
        for row in list_allocations_for_group(request.company_id, request.allocation_group_id)
        if str(row["status"]) != "cancelled"
    ]
    return ManualReconciliationAllocationResponseContract(
        company_id=request.company_id,
        allocation_group_id=request.allocation_group_id,
        status=AllocationStatus.CONFIRMED,
        reconciliation_status=reconciliation_status,
        items=allocations,
    )


def _refresh_approval_reconciliation_truth(
    *,
    connection: Connection,
    company_id: str,
    approval_ticket_id: str,
) -> None:
    """根据现存 allocation 重新计算审批单的对账真相。"""

    active_allocations = list_active_allocations_for_approval(
        connection,
        company_id=company_id,
        approval_ticket_id=approval_ticket_id,
    )
    if not active_allocations:
        update_approval_ticket_match(
            connection,
            approval_ticket_id=approval_ticket_id,
            matched_transaction_id=None,
            reconciliation_status=ReconciliationStatus.MISSING_TRANSACTION.value,
            match_score=None,
            match_source=None,
        )
        return

    approval_row = get_approval_ticket(company_id, approval_ticket_id)
    if approval_row is None:
        return
    approval_mapping = _mapping_to_dict(approval_row)
    allocated_amount_minor = sum(int(row["allocated_amount_minor"]) for row in active_allocations)
    transaction_ids = sorted({str(row["bank_transaction_id"]) for row in active_allocations})
    all_confirmed = all(
        str(row["status"]) == AllocationStatus.CONFIRMED.value for row in active_allocations
    )
    balanced = abs(
        allocated_amount_minor - int(approval_mapping["amount_minor"])
    ) <= AMOUNT_TOLERANCE_MINOR
    reconciliation_status = (
        ReconciliationStatus.MATCHED
        if all_confirmed and balanced
        else ReconciliationStatus.PARTIAL_MATCH
    )
    update_approval_ticket_match(
        connection,
        approval_ticket_id=approval_ticket_id,
        matched_transaction_id=transaction_ids[0] if len(transaction_ids) == 1 else None,
        reconciliation_status=reconciliation_status.value,
        match_score=100 if reconciliation_status is ReconciliationStatus.MATCHED else 75,
        match_source=_infer_allocation_match_source(active_allocations),
    )


def _refresh_transaction_reconciliation_truth(
    *,
    connection: Connection,
    company_id: str,
    transaction_id: str,
) -> None:
    """根据现存 allocation 重新计算流水的对账真相。"""

    active_allocations = list_active_allocations_for_transaction(
        connection,
        company_id=company_id,
        transaction_id=transaction_id,
    )
    if not active_allocations:
        update_transaction_reconciliation_status(
            connection,
            transaction_id=transaction_id,
            reconciliation_status="pending",
        )
        return

    transaction_row = get_transaction(company_id, transaction_id)
    if transaction_row is None:
        return
    transaction_mapping = _mapping_to_dict(transaction_row)
    allocated_amount_minor = sum(int(row["allocated_amount_minor"]) for row in active_allocations)
    all_confirmed = all(
        str(row["status"]) == AllocationStatus.CONFIRMED.value for row in active_allocations
    )
    balanced = (
        abs(allocated_amount_minor - abs(int(transaction_mapping["amount_minor"])))
        <= AMOUNT_TOLERANCE_MINOR
    )
    reconciliation_status = (
        ReconciliationStatus.MATCHED
        if all_confirmed and balanced
        else ReconciliationStatus.PARTIAL_MATCH
    )
    update_transaction_reconciliation_status(
        connection,
        transaction_id=transaction_id,
        reconciliation_status=reconciliation_status.value,
    )


def _group_lines_by_approval(lines: Sequence[Any]) -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = defaultdict(list)
    for line in lines:
        grouped[line.approval_ticket_id].append(line)
    return grouped


def _group_lines_by_transaction(lines: Sequence[Any]) -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = defaultdict(list)
    for line in lines:
        grouped[line.bank_transaction_id].append(line)
    return grouped


def _resolve_manual_reconciliation_status(
    *,
    lines: Sequence[Any],
    approvals_by_id: Mapping[str, Mapping[str, Any]],
    transactions_by_id: Mapping[str, Mapping[str, Any]],
) -> ReconciliationStatus:
    """根据人工分摊行判断最终 reconciliation_status。"""

    allocated_by_approval: dict[str, int] = defaultdict(int)
    allocated_by_transaction: dict[str, int] = defaultdict(int)
    for line in lines:
        allocated_by_approval[line.approval_ticket_id] += line.allocated_amount_minor
        allocated_by_transaction[line.bank_transaction_id] += line.allocated_amount_minor

    approvals_balanced = all(
        abs(allocated_by_approval[approval_id] - int(approval_row["amount_minor"]))
        <= AMOUNT_TOLERANCE_MINOR
        for approval_id, approval_row in approvals_by_id.items()
    )
    transactions_balanced = all(
        abs(allocated_by_transaction[transaction_id] - abs(int(transaction_row["amount_minor"])))
        <= AMOUNT_TOLERANCE_MINOR
        for transaction_id, transaction_row in transactions_by_id.items()
    )
    if approvals_balanced and transactions_balanced:
        return ReconciliationStatus.MATCHED
    return ReconciliationStatus.PARTIAL_MATCH


def _assert_manual_allocation_line_pcg(line: Any) -> None:
    """校验人工分摊行最终过账科目。

    AI 编辑注释：审批单或 OCR 凭证上的科目只是预填建议；一旦用户提交凭证级
    allocation line，`allocated_pcg_code` 就是 recognition 过账会读取的最终科目。
    因此后端不能允许凭证级分摊静默缺科目，也不能接受不在受控 PCG 主数据里的编码。
    """

    is_voucher_level_line = bool(
        line.invoice_id
        or line.source_file_id
        or (line.source_line_id and line.source_line_id != line.approval_ticket_id)
    )
    if is_voucher_level_line and not line.allocated_pcg_code:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="allocated_pcg_code required for voucher-level allocation",
        )
    if line.allocated_pcg_code and get_pcg_category(line.allocated_pcg_code) is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="allocated_pcg_code is not an active PCG category",
        )


def _infer_allocation_match_source(
    active_allocations: Sequence[Mapping[str, Any] | RowMapping],
) -> str:
    match_modes = {str(row["match_mode"]) for row in active_allocations}
    if match_modes == {AllocationMatchMode.MANUAL.value}:
        return "manual_allocation"
    return "advanced_reconciliation"


def _serialize_allocation_row(
    row: Mapping[str, Any] | RowMapping,
) -> dict[str, Any]:
    payload = _mapping_to_dict(row)
    payload.pop("created_at", None)
    payload.pop("updated_at", None)
    payload["confirmed_at"] = (
        _isoformat(payload.get("confirmed_at")) if payload.get("confirmed_at") else None
    )
    return payload


def _assert_company_scope(*, auth_context: AuthContext, company_id: str) -> None:
    if auth_context.role is AppRole.SYSTEM:
        return
    if company_id != auth_context.company_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request company_id does not match auth context",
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
