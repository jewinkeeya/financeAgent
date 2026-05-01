"""流水详情页手工对账抽屉服务。

本模块只承接“单笔银行流水 -> 多个审批单分录”的 scoped drawer 读写。最终落库仍复用
既有人工 allocation 服务，避免详情页交互把通用 N:N / N:1 / 1:N 分摊能力收窄。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.engine import RowMapping

from keeya_api.application.reconciliation_manual_adjust_service import (
    _refresh_approval_reconciliation_truth,
    _refresh_transaction_reconciliation_truth,
    upsert_manual_reconciliation_allocations,
)
from keeya_api.application.reconciliation_voucher_allocation_service import (
    build_voucher_allocation_lines,
    voucher_line_to_contract_payload,
)
from keeya_api.application.reconciliation_voucher_pcg_memory_service import (
    apply_voucher_pcg_rule_memory,
)
from keeya_api.constants.classification import INBOUND_TICKET_TYPES, OUTBOUND_TICKET_TYPES
from keeya_api.infra.approval_voucher_allocation_store import (
    list_confirmed_voucher_invoices_for_approval,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.reconciliation_transaction_allocation_store import (
    build_transaction_allocation_group_id,
    cancel_transaction_allocations_outside_submission,
    get_approval_terminal_decision,
    get_approval_ticket_row,
    get_transaction_row,
    list_active_allocations_for_approval_ids,
    list_active_transaction_allocations,
    list_transaction_allocation_candidates,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ManualReconciliationAllocationCandidateContract,
    ManualReconciliationAllocationLineContract,
    ManualReconciliationAllocationRequestContract,
    ManualReconciliationAllocationResponseContract,
    ManualReconciliationTransactionAllocationDraftResponseContract,
    ManualReconciliationTransactionAllocationRequestContract,
    ReconciliationAllocationContract,
)
from keeya_domain import AllocationDirection, AllocationStatus, ReconciliationStatus
from migrations.schema import accounting_events


def get_transaction_allocation_draft(
    *,
    auth_context: AuthContext,
    transaction_id: str,
) -> ManualReconciliationTransactionAllocationDraftResponseContract:
    """读取单流水抽屉的初始分录和可选审批单候选。"""

    with get_engine().begin() as connection:
        transaction_row = get_transaction_row(
            connection,
            company_id=auth_context.company_id,
            transaction_id=transaction_id,
        )
        if transaction_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="transaction not found",
            )

        # 候选审批单必须由后端按审批状态、方向和 active allocation 过滤；前端只负责展示与提交，
        # 不能把通用 approvals 列表当成对账候选 truth source。
        existing_lines = [
            ReconciliationAllocationContract.model_validate(_serialize_allocation_row(row))
            for row in list_active_transaction_allocations(
                connection,
                company_id=auth_context.company_id,
                transaction_id=transaction_id,
            )
        ]
        candidates = []
        for row in list_transaction_allocation_candidates(
            connection,
            company_id=auth_context.company_id,
            transaction_amount_minor=int(transaction_row["amount_minor"]),
        ):
            voucher_invoice_rows = list_confirmed_voucher_invoices_for_approval(
                connection,
                company_id=auth_context.company_id,
                approval_row=row,
            )
            voucher_lines = build_voucher_allocation_lines(
                approval_row=row,
                invoice_rows=voucher_invoice_rows,
            )
            voucher_lines = apply_voucher_pcg_rule_memory(
                auth_context=auth_context,
                approval_row=row,
                invoice_rows=voucher_invoice_rows,
                voucher_lines=voucher_lines,
            )
            candidates.append(_candidate_from_row(row, voucher_lines=voucher_lines))

    return ManualReconciliationTransactionAllocationDraftResponseContract(
        company_id=auth_context.company_id,
        transaction_id=transaction_id,
        allocation_group_id=build_transaction_allocation_group_id(transaction_id),
        existing_lines=existing_lines,
        candidates=candidates,
    )


def upsert_transaction_reconciliation_allocations(
    *,
    auth_context: AuthContext,
    transaction_id: str,
    request: ManualReconciliationTransactionAllocationRequestContract,
) -> ManualReconciliationAllocationResponseContract:
    """保存单流水抽屉提交的人工对账分录。"""

    allocation_group_id = build_transaction_allocation_group_id(transaction_id)
    approval_ids = [line.approval_ticket_id for line in request.lines]
    with get_engine().begin() as connection:
        transaction_row = get_transaction_row(
            connection,
            company_id=auth_context.company_id,
            transaction_id=transaction_id,
        )
        if transaction_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="transaction not found",
            )
        _assert_allocation_group_not_posted(
            connection=connection,
            company_id=auth_context.company_id,
            allocation_group_id=allocation_group_id,
        )

        expected_direction = _direction_for_transaction(int(transaction_row["amount_minor"]))
        for line in request.lines:
            _assert_line_targets_path_transaction(line=line, transaction_id=transaction_id)
            _assert_positive_allocation_amount(line)
            _assert_line_direction(line=line, expected_direction=expected_direction)

            approval_row = get_approval_ticket_row(
                connection,
                company_id=auth_context.company_id,
                approval_ticket_id=line.approval_ticket_id,
            )
            if approval_row is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"approval ticket not found: {line.approval_ticket_id}",
                )
            voucher_invoice_rows = list_confirmed_voucher_invoices_for_approval(
                connection,
                company_id=auth_context.company_id,
                approval_row=approval_row,
            )
            voucher_lines = build_voucher_allocation_lines(
                approval_row=approval_row,
                invoice_rows=voucher_invoice_rows,
            )
            _assert_line_voucher_scope(line=line, voucher_lines=voucher_lines)
            _assert_approval_ticket_type_matches_transaction(
                approval_row,
                transaction_amount_minor=int(transaction_row["amount_minor"]),
            )
            terminal_decision = get_approval_terminal_decision(
                connection,
                company_id=auth_context.company_id,
                approval_ticket_id=line.approval_ticket_id,
            )
            _assert_approval_can_be_allocated(approval_row, terminal_decision=terminal_decision)

        # 保存前重新检查候选是否已经被其他对账确认占用；同一 drawer 自己的现有 line 可以更新，
        # 其他 transaction/group 的 active allocation 视为 stale candidate，要求用户刷新。
        for allocation_row in list_active_allocations_for_approval_ids(
            connection,
            company_id=auth_context.company_id,
            approval_ticket_ids=approval_ids,
        ):
            same_drawer_line = (
                str(allocation_row["bank_transaction_id"]) == transaction_id
                and str(allocation_row["allocation_group_id"]) == allocation_group_id
            )
            if not same_drawer_line:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="approval ticket has already been allocated",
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
    if not request.lines:
        _cancel_transaction_lines_and_refresh(
            company_id=auth_context.company_id,
            transaction_id=transaction_id,
            allocation_group_id=allocation_group_id,
            keep_pairs=keep_pairs,
            keep_line_keys=keep_line_keys,
        )
        return ManualReconciliationAllocationResponseContract(
            company_id=auth_context.company_id,
            allocation_group_id=allocation_group_id,
            status=AllocationStatus.CANCELLED,
            reconciliation_status=ReconciliationStatus.MISSING_APPROVAL,
            items=[],
        )

    scoped_request = ManualReconciliationAllocationRequestContract(
        company_id=auth_context.company_id,
        allocation_group_id=allocation_group_id,
        reasoning=request.reasoning,
        lines=request.lines,
    )
    response = upsert_manual_reconciliation_allocations(
        auth_context=auth_context,
        request=scoped_request,
    )
    _cancel_transaction_lines_and_refresh(
        company_id=auth_context.company_id,
        transaction_id=transaction_id,
        allocation_group_id=allocation_group_id,
        keep_pairs=keep_pairs,
        keep_line_keys=keep_line_keys,
    )
    return response


def _assert_allocation_group_not_posted(
    *,
    connection: Any,
    company_id: str,
    allocation_group_id: str,
) -> None:
    """posted settlement 后禁止静默改写 allocation group。"""

    posted_event = connection.execute(
        select(accounting_events.c.event_id).where(
            accounting_events.c.company_id == company_id,
            accounting_events.c.source_type == "allocation_group",
            accounting_events.c.source_id == allocation_group_id,
            accounting_events.c.status == "posted",
            accounting_events.c.event_type.in_(
                (
                    "employee_reimbursement_settlement",
                    "supplier_settlement",
                    "customer_collection",
                )
            ),
        )
    ).first()
    if posted_event is not None:
        # AI 编辑注释：
        # allocation 是 settlement 金额真相。只要 settlement 已 posted，
        # 后续修改都必须通过 reversal + 新 allocation group 表达，不能在原 group
        # 上静默覆盖金额或 PCG，否则总账和对账工作台会出现不可解释差异。
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="posted_settlement_allocation_is_locked",
        )


def _assert_line_targets_path_transaction(
    *,
    line: ManualReconciliationAllocationLineContract,
    transaction_id: str,
) -> None:
    if line.bank_transaction_id != transaction_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="line bank_transaction_id must match path transaction_id",
        )


def _assert_positive_allocation_amount(line: ManualReconciliationAllocationLineContract) -> None:
    if line.allocated_amount_minor <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="allocated_amount_minor must be positive",
        )


def _assert_line_direction(
    *,
    line: ManualReconciliationAllocationLineContract,
    expected_direction: AllocationDirection,
) -> None:
    if line.allocation_direction != expected_direction:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="allocation_direction does not match transaction direction",
    )


def _assert_line_voucher_scope(
    *,
    line: ManualReconciliationAllocationLineContract,
    voucher_lines: Sequence[Any],
) -> None:
    if not any((line.source_line_id, line.invoice_id, line.source_file_id)):
        return
    source_line_id = line.source_line_id or line.invoice_id or line.approval_ticket_id
    voucher_line = next(
        (candidate for candidate in voucher_lines if candidate.source_line_id == source_line_id),
        None,
    )
    if voucher_line is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="source_line_id does not belong to approval ticket",
        )
    if line.invoice_id is not None and line.invoice_id != voucher_line.invoice_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="invoice_id does not match source_line_id",
        )
    if line.source_file_id is not None and line.source_file_id != voucher_line.source_file_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="source_file_id does not match source_line_id",
        )


def _assert_approval_can_be_allocated(
    approval_row: Mapping[str, Any] | RowMapping,
    *,
    terminal_decision: str | None,
) -> None:
    approval_status = str(approval_row["status"])
    if approval_status == "approved":
        return
    if approval_status == "closed" and terminal_decision == "approved":
        return
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="approval ticket is not approved for reconciliation",
    )


def _assert_approval_ticket_type_matches_transaction(
    approval_row: Mapping[str, Any] | RowMapping,
    *,
    transaction_amount_minor: int,
) -> None:
    if transaction_amount_minor < 0:
        allowed_ticket_types = OUTBOUND_TICKET_TYPES
    elif transaction_amount_minor > 0:
        allowed_ticket_types = INBOUND_TICKET_TYPES
    else:
        allowed_ticket_types = {*OUTBOUND_TICKET_TYPES, *INBOUND_TICKET_TYPES}
    if str(approval_row["ticket_type"]) in allowed_ticket_types:
        return
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="approval ticket type does not match transaction direction",
    )


def _cancel_transaction_lines_and_refresh(
    *,
    company_id: str,
    transaction_id: str,
    allocation_group_id: str,
    keep_pairs: set[tuple[str, str]],
    keep_line_keys: set[tuple[str, str, str]] | None = None,
) -> None:
    with get_engine().begin() as connection:
        cancelled_rows = cancel_transaction_allocations_outside_submission(
            connection,
            company_id=company_id,
            transaction_id=transaction_id,
            allocation_group_id=allocation_group_id,
            keep_pairs=keep_pairs,
            keep_line_keys=keep_line_keys,
        )
        removed_approval_ids = {str(row["source_object_id"]) for row in cancelled_rows}
        for approval_ticket_id in removed_approval_ids:
            # 删除抽屉 line 后必须回刷审批单侧真相，避免被移除的旧关系继续显示为已匹配。
            _refresh_approval_reconciliation_truth(
                connection=connection,
                company_id=company_id,
                approval_ticket_id=approval_ticket_id,
            )
        # 当前流水无论删空还是替换旧 group，都要按 active allocation truth 重新计算状态。
        _refresh_transaction_reconciliation_truth(
            connection=connection,
            company_id=company_id,
            transaction_id=transaction_id,
        )


def _direction_for_transaction(amount_minor: int) -> AllocationDirection:
    if amount_minor < 0:
        return AllocationDirection.OUTBOUND
    return AllocationDirection.INBOUND


def _candidate_from_row(
    row: Mapping[str, Any] | RowMapping,
    *,
    voucher_lines: Sequence[Any],
) -> ManualReconciliationAllocationCandidateContract:
    payload = _mapping_to_dict(row)
    approval_ticket_id = str(payload["id"])
    return ManualReconciliationAllocationCandidateContract(
        approval_ticket_id=approval_ticket_id,
        ticket_type=str(payload["ticket_type"]),
        title=(
            _nullable_str(payload.get("external_reference"))
            or _nullable_str(payload.get("source_doc_id"))
        ),
        counterparty_name=_nullable_str(payload.get("counterparty_name")),
        amount_minor=int(payload["amount_minor"]),
        currency=str(payload.get("currency") or "EUR"),
        expected_date=(
            _isoformat(payload.get("expected_date")) if payload.get("expected_date") else None
        ),
        due_date=_isoformat(payload.get("due_date")) if payload.get("due_date") else None,
        reconciliation_status=_nullable_str(payload.get("reconciliation_status")),
        detail_href=f"/app/approvals/{approval_ticket_id}",
        voucher_lines=[voucher_line_to_contract_payload(line) for line in voucher_lines],
    )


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
