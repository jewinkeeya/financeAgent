"""对账自动匹配编排服务。

AI 拆分后，本模块只负责 PRD09 自动匹配的顶层流程、match/allocation 写入和
返回项构造。候选评分、人工分摊和 readiness/policy 已下沉到子模块，避免 12 号
假拆分残留继续让 match service 承载全部职责。
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.reconciliation_candidate_service import (
    _find_many_approvals_to_one_transaction,
    _has_multiple_single_candidates,
    _pick_best_single_transaction,
    _resolve_allocation_direction,
)
from keeya_api.application.reconciliation_readiness_service import (
    _evaluate_expense_policy,
)
from keeya_api.application.reconciliation_voucher_allocation_service import (
    build_voucher_allocation_lines,
)
from keeya_api.infra.approval_voucher_allocation_store import (
    list_confirmed_voucher_invoices_for_approval,
)
from keeya_api.infra.approval_workflow_store import get_consumable_approval_invoice
from keeya_api.infra.classification_store import (
    cancel_allocations_not_in_group,
    list_match_candidate_approvals,
    list_match_candidate_transactions,
    supersede_stale_reconciliation_truth,
    update_approval_ticket_match,
    update_transaction_reconciliation_status,
    upsert_approval_transaction_match,
    upsert_reconciliation_allocation,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.telemetry import log_backend_task_lifecycle_events, normalize_backend_task_role
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    MatchInvoiceItemContract,
    MatchInvoiceRequestContract,
    MatchInvoiceResponseContract,
)
from keeya_domain import (
    AllocationMatchMode,
    AllocationStatus,
    AppRole,
    MatchConfidence,
    ReconciliationStatus,
)

logger = logging.getLogger(__name__)
CLASSIFICATION_MODULE_NAME = "classification"
RECONCILIATION_TOOL_NAME = "match_invoice"


def run_reconciliation_matching(
    *,
    auth_context: AuthContext,
    request: MatchInvoiceRequestContract,
) -> MatchInvoiceResponseContract:
    """执行自动对账匹配。

    该编排先处理一对一高置信匹配，再尝试多审批单对单流水的 group match，最后把剩余
    审批单显式记为 `no_match`。这样前端和 reviewer 都能看到“未匹配”是经过判断后的
    结果，而不是任务中断或遗漏。
    """

    _assert_company_scope(auth_context=auth_context, company_id=request.company_id)
    approvals = [
        _mapping_to_dict(row)
        for row in list_match_candidate_approvals(
            request.company_id,
            approval_ticket_id=request.approval_ticket_id,
        )
    ]
    candidate_transactions = [
        _mapping_to_dict(row)
        for row in list_match_candidate_transactions(
            request.company_id,
            transaction_id=request.transaction_id,
        )
    ]

    batch_id = f"match-batch:{uuid4()}"
    items: list[dict[str, object]] = []
    matched_count = 0
    unmatched_count = 0
    processed_approval_ids: set[str] = set()
    used_transaction_ids: set[str] = set()

    with get_engine().begin() as connection:
        for approval_row in approvals:
            approval_id = str(approval_row["id"])
            if approval_id in processed_approval_ids:
                continue
            invoice_row_raw = get_consumable_approval_invoice(request.company_id, approval_row)
            invoice_row = _mapping_to_dict(invoice_row_raw) if invoice_row_raw is not None else None

            multiple_candidate = _has_multiple_single_candidates(
                approval_row=approval_row,
                invoice_row=invoice_row,
                candidate_transactions=candidate_transactions,
                excluded_transaction_ids=used_transaction_ids,
            )
            if multiple_candidate:
                # 候选出现并列时故意不上自动匹配，避免“看起来都像”的流水被误绑定；
                # 此时应落到人工分摊/人工确认，而不是按排序偶然性决定真相。
                unmatched_count += 1
                items.append(
                    _build_match_item(
                        approval_row=approval_row,
                        invoice_row=invoice_row,
                        transaction_id=None,
                        allocation_group_id=None,
                        match_status="multiple_candidates",
                        reconciliation_status=ReconciliationStatus.PARTIAL_MATCH,
                        score=None,
                        allocation_status=None,
                        policy_warning=None,
                    )
                )
                processed_approval_ids.add(approval_id)
                continue

            single_match = _pick_best_single_transaction(
                approval_row=approval_row,
                invoice_row=invoice_row,
                candidate_transactions=candidate_transactions,
                excluded_transaction_ids=used_transaction_ids,
            )
            if single_match is not None:
                tx = single_match["transactions"][0]
                policy_status, policy_warning = _evaluate_expense_policy(
                    approval_row=approval_row,
                    invoice_row=invoice_row,
                    transaction_rows=[tx],
                )
                allocation_status = (
                    AllocationStatus.DRAFT
                    if policy_status == "overdue"
                    else AllocationStatus.CONFIRMED
                )
                reconciliation_status = (
                    ReconciliationStatus.PARTIAL_MATCH
                    if allocation_status is AllocationStatus.DRAFT
                    else ReconciliationStatus.MATCHED
                )
                # 费用时效超期时允许先保留候选关系，但 allocation 必须停在 draft，
                # 让后续人工 override 明确留下痕迹，而不是直接伪装成已清账。
                allocation_group_id = f"allocation-group:{approval_id}"
                supersede_stale_reconciliation_truth(
                    connection,
                    company_id=request.company_id,
                    approval_ticket_id=approval_id,
                    keep_transaction_id=str(tx["id"]),
                )
                _write_match_group(
                    connection=connection,
                    company_id=request.company_id,
                    approval_rows=[approval_row],
                    transaction_rows=[tx],
                    invoice_rows={approval_id: invoice_row},
                    batch_id=batch_id,
                    allocation_group_id=allocation_group_id,
                    match_mode=AllocationMatchMode.AUTO_1_1,
                    allocation_status=allocation_status,
                    reconciliation_status=reconciliation_status,
                    match_status=(
                        "policy_review_required"
                        if allocation_status is AllocationStatus.DRAFT
                        else "unique_match"
                    ),
                    score=float(single_match["score"]),
                    match_confidence=(
                        MatchConfidence.HIGH
                        if allocation_status is AllocationStatus.CONFIRMED
                        else MatchConfidence.MEDIUM
                    ),
                    match_source=str(single_match["match_source"]),
                    confirmed_by=auth_context.user_id,
                    policy_warning=policy_warning,
                    policy_override=False,
                )
                items.append(
                    _build_match_item(
                        approval_row=approval_row,
                        invoice_row=invoice_row,
                        transaction_id=str(tx["id"]),
                        allocation_group_id=allocation_group_id,
                        match_status=(
                            "policy_review_required"
                            if allocation_status is AllocationStatus.DRAFT
                            else "unique_match"
                        ),
                        reconciliation_status=reconciliation_status,
                        score=float(single_match["score"]),
                        allocation_status=allocation_status,
                        policy_warning=policy_warning,
                    )
                )
                processed_approval_ids.add(approval_id)
                used_transaction_ids.add(str(tx["id"]))
                if allocation_status is AllocationStatus.CONFIRMED:
                    matched_count += 1
                else:
                    unmatched_count += 1
                continue

        group_matches = _find_many_approvals_to_one_transaction(
            approvals=[row for row in approvals if str(row["id"]) not in processed_approval_ids],
            candidate_transactions=[
                row for row in candidate_transactions if str(row["id"]) not in used_transaction_ids
            ],
        )
        for group_match in group_matches:
            tx = group_match["transaction"]
            tx_id = str(tx["id"])
            approval_rows = group_match["approvals"]
            allocation_group_id = f"allocation-group:{tx_id}"
            invoice_rows = {
                str(approval["id"]): (
                    _mapping_to_dict(invoice_row_raw)
                    if (
                        invoice_row_raw := get_consumable_approval_invoice(
                            request.company_id,
                            approval,
                        )
                    )
                    is not None
                    else None
                )
                for approval in approval_rows
            }
            _write_match_group(
                connection=connection,
                company_id=request.company_id,
                approval_rows=approval_rows,
                transaction_rows=[tx],
                invoice_rows=invoice_rows,
                batch_id=batch_id,
                allocation_group_id=allocation_group_id,
                match_mode=AllocationMatchMode.AUTO_N_1,
                allocation_status=AllocationStatus.CONFIRMED,
                reconciliation_status=ReconciliationStatus.MATCHED,
                match_status="group_match",
                score=float(group_match["score"]),
                match_confidence=MatchConfidence.HIGH,
                match_source="group_scoring",
                confirmed_by=auth_context.user_id,
                policy_warning=None,
                policy_override=False,
            )
            # group match 只在组合金额与证据都足够强时才落地，且统一复用一组 allocation_group_id，
            # 便于后续人工审查整个分摊组，而不是分散成多条互相看不见的关系。
            for approval_row in approval_rows:
                approval_id = str(approval_row["id"])
                items.append(
                    _build_match_item(
                        approval_row=approval_row,
                        invoice_row=invoice_rows[approval_id],
                        transaction_id=tx_id,
                        allocation_group_id=allocation_group_id,
                        match_status="group_match",
                        reconciliation_status=ReconciliationStatus.MATCHED,
                        score=float(group_match["score"]),
                        allocation_status=AllocationStatus.CONFIRMED,
                        policy_warning=None,
                    )
                )
                processed_approval_ids.add(approval_id)
                matched_count += 1
            used_transaction_ids.add(tx_id)

        for approval_row in approvals:
            approval_id = str(approval_row["id"])
            if approval_id in processed_approval_ids:
                continue
            invoice_row_raw = get_consumable_approval_invoice(request.company_id, approval_row)
            invoice_row = _mapping_to_dict(invoice_row_raw) if invoice_row_raw is not None else None
            unmatched_count += 1
            items.append(
                _build_match_item(
                    approval_row=approval_row,
                    invoice_row=invoice_row,
                    transaction_id=None,
                    allocation_group_id=None,
                    match_status="no_match",
                    reconciliation_status=ReconciliationStatus.MISSING_TRANSACTION,
                    score=None,
                    allocation_status=None,
                    policy_warning=None,
                )
            )

    # 中文注释：同步 `/api/reconciliation/match` 也必须产出和批量分类一致的
    # queued -> running -> succeeded telemetry。否则前端、测试和审计链会看到
    # “数据真相已写入但任务事件为空”的断层，无法判断这次自动匹配是否完整执行。
    _log_reconciliation_task_telemetry(
        auth_context=auth_context,
        business_ref_type=_reconciliation_business_ref_type(request),
        business_ref_id=_reconciliation_business_ref_id(request),
    )
    return MatchInvoiceResponseContract(
        company_id=request.company_id,
        batch_id=batch_id,
        matched_count=matched_count,
        unmatched_count=unmatched_count,
        items=[MatchInvoiceItemContract.model_validate(item) for item in items],
    )


def _log_reconciliation_task_telemetry(
    *,
    auth_context: AuthContext,
    business_ref_type: str,
    business_ref_id: str,
) -> None:
    """记录自动对账同步入口的统一任务 telemetry。"""

    log_backend_task_lifecycle_events(
        logger=logger,
        message_template="classification_telemetry %s",
        module=CLASSIFICATION_MODULE_NAME,
        company_id=auth_context.company_id,
        role=normalize_backend_task_role(auth_context.role.value),
        channel=auth_context.channel.value,
        tool_name=RECONCILIATION_TOOL_NAME,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        job_type="reconciliation",
    )


def _reconciliation_business_ref_type(request: MatchInvoiceRequestContract) -> str:
    if request.approval_ticket_id is not None:
        return "approval_ticket"
    if request.transaction_id is not None:
        return "transaction"
    return "company_scope"


def _reconciliation_business_ref_id(request: MatchInvoiceRequestContract) -> str:
    if request.approval_ticket_id is not None:
        return request.approval_ticket_id
    if request.transaction_id is not None:
        return request.transaction_id
    return request.company_id


def _write_match_group(
    connection: Connection,
    *,
    company_id: str,
    approval_rows: Sequence[Mapping[str, Any]],
    transaction_rows: Sequence[Mapping[str, Any]],
    invoice_rows: Mapping[str, Mapping[str, Any] | None],
    batch_id: str,
    allocation_group_id: str,
    match_mode: AllocationMatchMode,
    allocation_status: AllocationStatus,
    reconciliation_status: ReconciliationStatus,
    match_status: str,
    score: float,
    match_confidence: MatchConfidence,
    match_source: str,
    confirmed_by: str | None,
    policy_warning: str | None,
    policy_override: bool,
) -> None:
    """把自动匹配结果写入 match 与 allocation 正式表。

    这里统一负责：
    - approval_transaction_matches 的候选/结论记录；
    - reconciliation_allocations 的清账真相；
    - 审批单与流水两侧的汇总状态回写。

    这样自动匹配和人工分摊最终都能收敛到同一套下游读取语义。
    """

    now = datetime.now(UTC)
    allocated_by_transaction: dict[str, int] = defaultdict(int)
    keep_pairs: set[tuple[str, str]] = set()
    keep_line_keys: set[tuple[str, str, str]] = set()
    if len(transaction_rows) == 1 and len(approval_rows) > 1:
        transaction_id = str(transaction_rows[0]["id"])
        for approval_row in approval_rows:
            allocated_by_transaction[transaction_id] += int(approval_row["amount_minor"])
    for approval_row in approval_rows:
        approval_id = str(approval_row["id"])
        invoice_row = invoice_rows.get(approval_id)
        voucher_invoice_rows = list_confirmed_voucher_invoices_for_approval(
            connection,
            company_id=company_id,
            approval_row=approval_row,
        )
        voucher_lines = build_voucher_allocation_lines(
            approval_row=approval_row,
            invoice_rows=voucher_invoice_rows,
        )
        voucher_invoice_rows_by_id = {str(row["id"]): row for row in voucher_invoice_rows}
        if len(transaction_rows) == 1:
            assigned_transactions = [transaction_rows[0]]
        elif len(approval_rows) == 1:
            assigned_transactions = list(transaction_rows)
        else:
            assigned_transactions = list(transaction_rows)
        for transaction_row in assigned_transactions:
            tx_id = str(transaction_row["id"])
            allocated_amount_minor = (
                int(approval_row["amount_minor"])
                if len(transaction_rows) == 1
                else min(
                    abs(int(transaction_row["amount_minor"])),
                    int(approval_row["amount_minor"]) - allocated_by_transaction[tx_id],
                )
            )
            if len(transaction_rows) > 1:
                allocated_by_transaction[tx_id] += allocated_amount_minor
            # 中文注释：匹配表只记录审批单和流水的正式匹配真相；
            # 票据证据仍通过 approval evidence resolver 从审批单侧回看。
            upsert_approval_transaction_match(
                connection,
                company_id=company_id,
                approval_ticket_id=approval_id,
                transaction_id=tx_id,
                batch_id=batch_id,
                match_status=match_status,
                reconciliation_status=reconciliation_status.value,
                score=score,
                match_confidence=match_confidence.value,
                match_source=match_source,
                candidate_rank=1,
                collision_group_key=None,
                notes="matched by advanced reconciliation",
            )
            allocation_lines = (
                voucher_lines
                if len(transaction_rows) == 1
                else [
                    build_voucher_allocation_lines(
                        approval_row={**approval_row, "amount_minor": allocated_amount_minor},
                        invoice_rows=[],
                    )[0]
                ]
            )
            for allocation_line in allocation_lines:
                line_invoice_row = (
                    voucher_invoice_rows_by_id.get(allocation_line.invoice_id)
                    if allocation_line.invoice_id is not None
                    else invoice_row
                )
                # AI 编辑注释：自动对账写 allocation 时就冻结到凭证行。
                # 这样同一审批单下多张凭证可以各自保留 OCR 建议科目和分摊金额，
                # 后续过账读取 allocation truth，而不是再回退成审批单级单一科目。
                upsert_reconciliation_allocation(
                    connection,
                    allocation_group_id=allocation_group_id,
                    company_id=company_id,
                    source_object_type="approval_ticket",
                    source_object_id=approval_id,
                    source_line_id=allocation_line.source_line_id,
                    approval_ticket_id=approval_id,
                    invoice_id=allocation_line.invoice_id,
                    source_file_id=allocation_line.source_file_id,
                    bank_transaction_id=tx_id,
                    allocated_amount_minor=allocation_line.allocated_amount_minor,
                    currency=str(transaction_row["currency"]),
                    allocation_direction=_resolve_allocation_direction(transaction_row),
                    allocated_pcg_code=allocation_line.allocated_pcg_code,
                    allocation_basis=allocation_line.allocation_basis,
                    match_mode=match_mode.value,
                    match_evidence_json={
                        "external_reference": _nullable_str(approval_row.get("external_reference")),
                        "invoice_number": (
                            _nullable_str(line_invoice_row.get("invoice_number"))
                            if line_invoice_row
                            else None
                        ),
                        "source_line_id": allocation_line.source_line_id,
                        "invoice_id": allocation_line.invoice_id,
                        "source_file_id": allocation_line.source_file_id,
                        "ocr_invoice_amount_minor": allocation_line.ocr_amount_minor,
                        "allocated_pcg_code": allocation_line.allocated_pcg_code,
                        "allocation_basis": allocation_line.allocation_basis,
                        "score": score,
                        "policy_warning": policy_warning,
                        "policy_override": policy_override,
                    },
                    confidence=score / 100.0,
                    confirmed_by=confirmed_by,
                    confirmed_at=now if allocation_status is AllocationStatus.CONFIRMED else None,
                    status=allocation_status.value,
                )
                keep_pairs.add((approval_id, tx_id))
                keep_line_keys.add((approval_id, tx_id, allocation_line.source_line_id))
        update_approval_ticket_match(
            connection,
            approval_ticket_id=approval_id,
            matched_transaction_id=(
                str(transaction_rows[0]["id"]) if len(transaction_rows) == 1 else None
            ),
            reconciliation_status=reconciliation_status.value,
            match_score=int(score),
            match_source=match_source,
        )
    for transaction_row in transaction_rows:
        update_transaction_reconciliation_status(
            connection,
            transaction_id=str(transaction_row["id"]),
            reconciliation_status=reconciliation_status.value,
        )
    cancel_allocations_not_in_group(
        connection,
        company_id=company_id,
        allocation_group_id=allocation_group_id,
        keep_pairs=keep_pairs,
        keep_line_keys=keep_line_keys,
    )


def _build_match_item(
    *,
    approval_row: Mapping[str, Any],
    invoice_row: Mapping[str, Any] | None,
    transaction_id: str | None,
    allocation_group_id: str | None,
    match_status: str,
    reconciliation_status: ReconciliationStatus,
    score: float | None,
    allocation_status: AllocationStatus | None,
    policy_warning: str | None,
) -> dict[str, object]:
    """构建 API 返回的单条匹配结果。"""

    return {
        "approval_ticket_id": str(approval_row["id"]),
        "invoice_id": _nullable_str(invoice_row.get("id")) if invoice_row else None,
        "transaction_id": transaction_id,
        "allocation_group_id": allocation_group_id,
        "match_status": match_status,
        "reconciliation_status": reconciliation_status.value,
        "score": score,
        "allocation_status": allocation_status.value if allocation_status is not None else None,
        "policy_warning": policy_warning,
    }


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
