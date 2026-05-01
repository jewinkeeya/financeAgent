"""OCR 凭证到审批草稿的 application 编排，submit 后才复用正式审批状态机。"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application import approval_external_service_purchase as external_purchase
from keeya_api.application.approval import (
    submit_customer_collection_approval,
    submit_expense_approval,
    submit_external_service_purchase_approval,
)
from keeya_api.application.approval_ocr_evidence_review import (
    build_approval_evidence_review_record,
    normalize_approval_ocr_precheck_for_review,
    sanitize_approval_evidence_review_fields,
)
from keeya_api.application.approval_response_mapper import (
    nullable_str as _nullable_str,
)
from keeya_api.application.approval_response_mapper import (
    string_list as _string_list,
)
from keeya_api.application.approval_response_mapper import (
    to_approval_ticket_contract as _to_approval_ticket_contract,
)
from keeya_api.application.approval_reviewed_evidence_promotion import promote_reviewed_evidence
from keeya_api.application.approval_submission_material import (
    dedupe as _dedupe,
)
from keeya_api.application.approval_submission_material import (
    int_value as _int_value,
)
from keeya_api.application.approval_submission_material import (
    mapping as _mapping,
)
from keeya_api.application.approval_submission_material import (
    mapping_list as _mapping_list,
)
from keeya_api.application.approval_submission_material import (
    material_json as _material_json,
)
from keeya_api.application.approval_submission_material import (
    now_iso as _now_iso,
)
from keeya_api.application.approval_submission_material import (
    positive_int_value as _positive_int_value,
)
from keeya_api.application.approval_submission_material import (
    stable_ticket_material as _stable_ticket_material,
)
from keeya_api.auth.actor_identity import (
    canonical_auth_user_id,
    canonical_company_actor_id,
    matches_auth_actor,
)
from keeya_api.infra.approval_duplicate_claim_store import (
    DuplicateApprovalClaimSummary,
    summarize_duplicate_approval_claims,
)
from keeya_api.infra.approval_workflow_store import (
    ApprovalEvidenceCrossCompanyError,
    append_workflow_context_snapshot,
    approval_ticket_row_to_payload,
    get_approval_ticket_row,
    get_latest_workflow_context_snapshot,
    insert_approval_action_log,
    resolve_approval_ocr_evidence,
    upsert_approval_ticket,
)
from keeya_api.infra.database import get_engine
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ApprovalDraftIntakeRequestContract,
    ApprovalDraftIntakeResponseContract,
    ApprovalSubmitCustomerCollectionRequestContract,
    ApprovalSubmitDraftRequestContract,
    ApprovalSubmitExpenseRequestContract,
    ApprovalSubmitExternalServicePurchaseRequestContract,
    ApprovalWorkflowResponseContract,
)
from keeya_domain import SourceChannel, VerificationStatus
from migrations.schema import approval_rule_hits

APPROVAL_DRAFT_STATUS = "draft"
APPROVAL_DRAFT_DELETED_STATUS = "draft_deleted"
APPROVAL_DRAFT_NODE = "applicant_draft"
APPROVAL_TICKET_ID_PREFIX = "approval_"
APPROVAL_TICKET_VERSION_CONFLICT_REASON = "approval_ticket_version_conflict"
DUPLICATE_CLAIM_WARNING_CODE = "duplicate_claim"
DUPLICATE_CLAIM_SCAN_TRUNCATED_WARNING_CODE = "duplicate_claim_scan_truncated"
_WORKFLOW_CONTEXT_RULE_CODE = "workflow_context_snapshot"
_APPROVAL_REQUEST_INSTANCE_RE = re.compile(r"^[A-Za-z0-9._:-]{1,80}$")


def create_approval_draft_from_ocr(
    *,
    auth_context: AuthContext,
    request: ApprovalDraftIntakeRequestContract,
) -> ApprovalDraftIntakeResponseContract:
    """根据持久化 source_file 与 OCR 证据状态创建或更新审批草稿。"""
    ticket_type = _ticket_type_from_intent(request.approval_intent)
    source_file_ids = _draft_source_file_ids(
        primary_source_file_id=request.source_file_id,
        extra_source_file_ids=request.source_file_ids,
    )
    source_file_id = source_file_ids[0]
    # 中文注释：草稿 applicant_id 与 draft 幂等键都使用 canonical user_id。
    # 否则同一用户先在 Teams 生成草稿、再到 Desktop 打开时，会因为 actor_id
    # 取值不同而生成第二张 draft，既破坏“同一审批单”语义，也会放大权限歧义。
    applicant_id = canonical_auth_user_id(auth_context)
    approval_request_instance_id = _normalize_approval_request_instance_id(
        request.approval_request_instance_id
    )
    draft_idempotency_key = _draft_idempotency_key(
        company_id=auth_context.company_id,
        source_file_ids=source_file_ids,
        applicant_id=applicant_id,
        approval_intent=request.approval_intent,
        approval_request_instance_id=approval_request_instance_id,
    )
    ticket_id = f"{APPROVAL_TICKET_ID_PREFIX}{draft_idempotency_key}"

    with get_engine().begin() as connection:
        precheck = _resolve_draft_ocr_evidence(
            connection,
            company_id=auth_context.company_id,
            source_file_ids=source_file_ids,
            ticket_type=ticket_type,
        )
        _first_evidence_item(precheck)
        existing_row = get_approval_ticket_row(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        if (
            existing_row is not None
            and str(existing_row["status"]) == APPROVAL_DRAFT_DELETED_STATUS
        ):
            # 删除草稿是软删除；同一上传材料再次触发草稿 intake 时，
            # 复用确定性 ticket_id 把旧行恢复为新的 draft，而不是物理删除或生成第二张草稿。
            existing_row = None
        if existing_row is not None and str(existing_row["status"]) != APPROVAL_DRAFT_STATUS:
            # 中文注释：同一 OCR + intent 已经被提交后，后续 OCR replay 或页面重试
            # 只能返回既有 ticket，不允许再创建第二个 draft 或把已提交单据改回 draft。
            ticket_payload = approval_ticket_row_to_payload(existing_row)
            workflow_context = (
                get_latest_workflow_context_snapshot(
                    connection,
                    company_id=auth_context.company_id,
                    ticket_id=ticket_id,
                )
                or {}
            )
            workflow_context = _replay_submitted_ticket_workflow_context(
                connection,
                company_id=auth_context.company_id,
                ticket_payload=ticket_payload,
                workflow_context=workflow_context,
            )
            return _draft_response(
                ticket_payload=ticket_payload,
                workflow_context=workflow_context,
                message="approval draft already submitted",
            )

        existing_ticket = (
            approval_ticket_row_to_payload(existing_row)
            if existing_row is not None
            else {
                "ticket_id": ticket_id,
                "company_id": auth_context.company_id,
                "ticket_type": ticket_type,
                "source_doc_id": source_file_id,
                "status": APPROVAL_DRAFT_STATUS,
                "current_node": APPROVAL_DRAFT_NODE,
                "applicant_id": applicant_id,
                "amount_minor": 0,
                "currency": "EUR",
                "source_channel": _source_channel_from_auth(auth_context).value,
                "counterparty_name": None,
                "expected_date": None,
                "evidence_source_file_ids": list(source_file_ids),
                "ticket_version": 1,
            }
        )
        existing_workflow_context = (
            get_latest_workflow_context_snapshot(
                connection,
                company_id=auth_context.company_id,
                ticket_id=ticket_id,
            )
            or {}
        )
        duplicate_claim_summary = _summarize_duplicate_approval_claims(
            connection,
            company_id=auth_context.company_id,
            source_file_ids=source_file_ids,
            current_ticket_id=ticket_id,
        )
        precheck = _normalize_draft_ocr_evidence_for_review(
            precheck=precheck,
            workflow_context=existing_workflow_context,
            ticket_type=ticket_type,
        )
        ticket_payload = _build_draft_ticket_payload(
            auth_context=auth_context,
            existing_ticket=existing_ticket,
            existing_workflow_context=existing_workflow_context,
            precheck=precheck,
            ticket_id=ticket_id,
            ticket_type=ticket_type,
            source_file_id=source_file_id,
            source_file_ids=source_file_ids,
            approval_intent=request.approval_intent,
            approval_request_instance_id=approval_request_instance_id,
            duplicate_claim_summary=duplicate_claim_summary,
            # 第一次 intake 使用聊天意图作为初始用途；已有 draft
            # 可能已经被申请人在卡片里保存过，重复 intake 不应把用户编辑覆盖回聊天原文。
            purpose_description=request.purpose_description if existing_row is None else None,
            purpose_description_provided=existing_row is None
            and request.purpose_description is not None,
            locale=_nullable_str(request.locale)
            or _nullable_str(existing_workflow_context.get("locale"))
            or "en-US",
            bump_version=False,
        )
        persisted_row, workflow_context = _persist_draft_payload(
            connection,
            company_id=auth_context.company_id,
            ticket_payload=ticket_payload,
        )

    return _draft_response(
        ticket_payload=approval_ticket_row_to_payload(persisted_row),
        workflow_context=workflow_context,
        message="approval draft accepted",
    )


def save_approval_draft(
    *,
    auth_context: AuthContext,
    ticket_id: str,
    request: ApprovalSubmitDraftRequestContract,
) -> ApprovalDraftIntakeResponseContract:
    """保存审批草稿的用户可编辑字段，不触发正式审批状态机。"""
    with get_engine().begin() as connection:
        row = get_approval_ticket_row(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="approval draft not found",
            )
        ticket = approval_ticket_row_to_payload(row)
        ticket["applicant_id"] = (
            canonical_company_actor_id(
                connection,
                company_id=auth_context.company_id,
                actor_id=ticket.get("applicant_id"),
            )
            or _nullable_str(ticket.get("applicant_id"))
        )
        workflow_context = (
            get_latest_workflow_context_snapshot(
                connection,
                company_id=auth_context.company_id,
                ticket_id=ticket_id,
            )
            or {}
        )
        _assert_can_edit_draft(
            ticket={**ticket, **workflow_context},
            auth_context=auth_context,
            submitted_ticket_version=request.ticket_version,
            actor_mismatch_message="only applicant can save approval draft",
        )
        source_file_ids = _source_file_ids_from_ticket(ticket, workflow_context)
        if not source_file_ids:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="approval draft source file is missing",
            )
        source_file_id = source_file_ids[0]
        precheck = _resolve_draft_ocr_evidence(
            connection,
            company_id=auth_context.company_id,
            source_file_ids=source_file_ids,
            ticket_type=_nullable_str(ticket.get("ticket_type")),
        )
        duplicate_claim_summary = _summarize_duplicate_approval_claims(
            connection,
            company_id=auth_context.company_id,
            source_file_ids=source_file_ids,
            current_ticket_id=ticket_id,
        )
        precheck = _normalize_draft_ocr_evidence_for_review(
            precheck=precheck,
            workflow_context=workflow_context,
            ticket_type=str(ticket["ticket_type"]),
        )
        # 保存草稿只持久化申请人确认页上的可编辑字段，并顺手刷新
        # OCR 快照；它不会调用 submit_*，因此不会写审批动作日志、通知或 PRD09 下游任务。
        ticket_payload = _build_draft_ticket_payload(
            auth_context=auth_context,
            existing_ticket=ticket,
            existing_workflow_context=workflow_context,
            precheck=precheck,
            ticket_id=ticket_id,
            ticket_type=str(ticket["ticket_type"]),
            source_file_id=source_file_id,
            source_file_ids=source_file_ids,
            approval_intent=_approval_intent_from_ticket_type(str(ticket["ticket_type"])),
            approval_request_instance_id=_nullable_str(
                workflow_context.get("approval_request_instance_id")
            ),
            duplicate_claim_summary=duplicate_claim_summary,
            purpose_description=request.purpose_description,
            purpose_description_provided="purpose_description" in request.model_fields_set,
            amount_minor=request.amount_minor,
            amount_minor_provided="amount_minor" in request.model_fields_set,
            locale=_nullable_str(workflow_context.get("locale")) or "en-US",
            bump_version=True,
        )
        persisted_row, refreshed_workflow_context = _persist_draft_payload(
            connection,
            company_id=auth_context.company_id,
            ticket_payload=ticket_payload,
        )

    return _draft_response(
        ticket_payload=approval_ticket_row_to_payload(persisted_row),
        workflow_context=refreshed_workflow_context,
        message="approval draft saved",
    )


def review_approval_draft_evidence(
    *,
    auth_context: AuthContext,
    ticket_id: str,
    source_file_id: str,
    ticket_version: int,
    reviewed_fields: Mapping[str, object],
) -> ApprovalDraftIntakeResponseContract:
    """保存单张 OCR 凭证的 Review 字段，并把金额重算回审批草稿。"""
    with get_engine().begin() as connection:
        row = get_approval_ticket_row(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="approval draft not found",
            )
        ticket = approval_ticket_row_to_payload(row)
        ticket["applicant_id"] = (
            canonical_company_actor_id(
                connection,
                company_id=auth_context.company_id,
                actor_id=ticket.get("applicant_id"),
            )
            or _nullable_str(ticket.get("applicant_id"))
        )
        workflow_context = (
            get_latest_workflow_context_snapshot(
                connection,
                company_id=auth_context.company_id,
                ticket_id=ticket_id,
            )
            or {}
        )
        _assert_can_edit_draft(
            ticket={**ticket, **workflow_context},
            auth_context=auth_context,
            submitted_ticket_version=ticket_version,
            actor_mismatch_message="only applicant can review approval draft evidence",
        )
        source_file_ids = _source_file_ids_from_ticket(ticket, workflow_context)
        if source_file_id not in source_file_ids:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="approval draft evidence not found",
            )
        sanitized_fields = sanitize_approval_evidence_review_fields(reviewed_fields)
        if not sanitized_fields:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "reason_code": "approval_draft_evidence_review_empty",
                    "message": "reviewed_fields must contain at least one supported field",
                },
            )
        reviewed_at = _now_iso()
        evidence_reviews = _upsert_evidence_review_record(
            existing_reviews=_mapping_list(workflow_context.get("evidence_reviews")),
            review_record=build_approval_evidence_review_record(
                source_file_id=source_file_id,
                reviewed_fields=sanitized_fields,
                reviewed_at=reviewed_at,
                reviewed_by=canonical_auth_user_id(auth_context),
            ),
        )
        next_workflow_context = {**workflow_context, "evidence_reviews": evidence_reviews}
        precheck = _resolve_draft_ocr_evidence(
            connection,
            company_id=auth_context.company_id,
            source_file_ids=source_file_ids,
            ticket_type=_nullable_str(ticket.get("ticket_type")),
        )
        precheck = _normalize_draft_ocr_evidence_for_review(
            precheck=precheck,
            workflow_context=next_workflow_context,
            ticket_type=str(ticket["ticket_type"]),
        )
        duplicate_claim_summary = _summarize_duplicate_approval_claims(
            connection,
            company_id=auth_context.company_id,
            source_file_ids=source_file_ids,
            current_ticket_id=ticket_id,
        )
        # 中文注释：Review 是草稿复核字段，不回写 OCR confirmed_values。
        ticket_payload = _build_draft_ticket_payload(
            auth_context=auth_context,
            existing_ticket=ticket,
            existing_workflow_context=next_workflow_context,
            precheck=precheck,
            ticket_id=ticket_id,
            ticket_type=str(ticket["ticket_type"]),
            source_file_id=source_file_ids[0],
            source_file_ids=source_file_ids,
            approval_intent=_approval_intent_from_ticket_type(str(ticket["ticket_type"])),
            approval_request_instance_id=_nullable_str(
                workflow_context.get("approval_request_instance_id")
            ),
            duplicate_claim_summary=duplicate_claim_summary,
            locale=_nullable_str(workflow_context.get("locale")) or "en-US",
            bump_version=True,
        )
        persisted_row, refreshed_workflow_context = _persist_draft_payload(
            connection,
            company_id=auth_context.company_id,
            ticket_payload=ticket_payload,
        )

    return _draft_response(
        ticket_payload=approval_ticket_row_to_payload(persisted_row),
        workflow_context=refreshed_workflow_context,
        message="approval draft evidence reviewed",
    )


def delete_approval_draft(
    *,
    auth_context: AuthContext,
    ticket_id: str,
    request: ApprovalSubmitDraftRequestContract,
) -> ApprovalDraftIntakeResponseContract:
    """软删除审批草稿，不触发正式审批状态机。"""

    with get_engine().begin() as connection:
        row = get_approval_ticket_row(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="approval draft not found",
            )
        ticket = approval_ticket_row_to_payload(row)
        ticket["applicant_id"] = (
            canonical_company_actor_id(
                connection,
                company_id=auth_context.company_id,
                actor_id=ticket.get("applicant_id"),
            )
            or _nullable_str(ticket.get("applicant_id"))
        )
        workflow_context = (
            get_latest_workflow_context_snapshot(
                connection,
                company_id=auth_context.company_id,
                ticket_id=ticket_id,
            )
            or {}
        )
        _assert_can_edit_draft(
            ticket={**ticket, **workflow_context},
            auth_context=auth_context,
            submitted_ticket_version=request.ticket_version,
            actor_mismatch_message="only applicant can delete approval draft",
        )
        deleted_at = _now_iso()
        # 软删除只把 draft 标记为内部 `draft_deleted` 状态并保留原行。
        # 列表/详情读取会过滤该状态；审计上仍能通过 action log 追溯是谁删除了草稿。
        deleted_ticket_payload = {
            **ticket,
            **workflow_context,
            "status": APPROVAL_DRAFT_DELETED_STATUS,
            "current_node": APPROVAL_DRAFT_NODE,
            "ticket_version": (_int_value(ticket.get("ticket_version")) or 1) + 1,
            "updated_at": deleted_at,
        }
        persisted_row = upsert_approval_ticket(
            connection,
            company_id=auth_context.company_id,
            ticket_payload=deleted_ticket_payload,
        )
        insert_approval_action_log(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
            action_log_payload={
                "node_code": APPROVAL_DRAFT_NODE,
                "approver_id": canonical_auth_user_id(auth_context),
                "action": "approval.draft_delete",
                "comment": request.purpose_description or "approval draft deleted",
                "acted_at": deleted_at,
            },
        )

    return _draft_response(
        ticket_payload=approval_ticket_row_to_payload(persisted_row),
        workflow_context={
            **workflow_context,
            "draft_deleted_at": deleted_at,
            "draft_deleted_by": canonical_auth_user_id(auth_context),
        },
        message="approval draft deleted",
    )


def refresh_approval_draft_ocr_context(
    *,
    auth_context: AuthContext,
    ticket_id: str,
) -> None:
    """刷新 draft 审批单的 OCR 快照，供详情页和 Main Chat 轮询读取最新结果。"""
    with get_engine().begin() as connection:
        row = get_approval_ticket_row(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        if row is None or str(row["status"]) != APPROVAL_DRAFT_STATUS:
            return
        ticket = approval_ticket_row_to_payload(row)
        if _nullable_str(ticket.get("ticket_type")) not in {
            "expense",
            "external_service_purchase",
            "customer_collection",
        }:
            return
        workflow_context = (
            get_latest_workflow_context_snapshot(
                connection,
                company_id=auth_context.company_id,
                ticket_id=ticket_id,
            )
            or {}
        )
        source_file_ids = _source_file_ids_from_ticket(ticket, workflow_context)
        if not source_file_ids:
            return
        source_file_id = source_file_ids[0]
        precheck = _resolve_draft_ocr_evidence(
            connection,
            company_id=auth_context.company_id,
            source_file_ids=source_file_ids,
            ticket_type=_nullable_str(ticket.get("ticket_type")),
        )
        duplicate_claim_summary = _summarize_duplicate_approval_claims(
            connection,
            company_id=auth_context.company_id,
            source_file_ids=source_file_ids,
            current_ticket_id=ticket_id,
        )
        precheck = _normalize_draft_ocr_evidence_for_review(
            precheck=precheck,
            workflow_context=workflow_context,
            ticket_type=str(ticket["ticket_type"]),
        )
        ticket_payload = _build_draft_ticket_payload(
            auth_context=auth_context,
            existing_ticket=ticket,
            existing_workflow_context=workflow_context,
            precheck=precheck,
            ticket_id=ticket_id,
            ticket_type=str(ticket["ticket_type"]),
            source_file_id=source_file_id,
            source_file_ids=source_file_ids,
            approval_intent=_approval_intent_from_ticket_type(str(ticket["ticket_type"])),
            approval_request_instance_id=_nullable_str(
                workflow_context.get("approval_request_instance_id")
            ),
            duplicate_claim_summary=duplicate_claim_summary,
            locale=_nullable_str(workflow_context.get("locale")) or "en-US",
            # 详情轮询是“读路径上的刷新”，只把 OCR 已经变化的事实同步进草稿；
            # 用户保存过的金额/说明通过 workflow_context 标记保留，不会被 OCR 回填覆盖。
            bump_version=True,
        )
        if not _draft_material_changed(
            current_ticket=ticket,
            current_workflow_context=workflow_context,
            next_ticket_payload=ticket_payload,
        ):
            return
        _persist_draft_payload(
            connection,
            company_id=auth_context.company_id,
            ticket_payload=ticket_payload,
        )


def _build_draft_ticket_payload(
    *,
    auth_context: AuthContext,
    existing_ticket: Mapping[str, object],
    existing_workflow_context: Mapping[str, object],
    precheck: Mapping[str, object],
    ticket_id: str,
    ticket_type: str,
    source_file_id: str,
    source_file_ids: Sequence[str],
    approval_intent: str,
    approval_request_instance_id: str | None,
    duplicate_claim_summary: DuplicateApprovalClaimSummary,
    locale: str,
    purpose_description: str | None = None,
    purpose_description_provided: bool = False,
    amount_minor: int | None = None,
    amount_minor_provided: bool = False,
    bump_version: bool = False,
) -> dict[str, object]:
    primary_evidence_item = _first_usable_evidence_item_or_none(precheck)
    # AI 编辑注释：审批草稿顶层金额/客户是“待提交表单的预填值”，不是
    # confirmed OCR 真相源。InterGaz 这类 WARN / pending_confirmation 凭证
    # 已经有 normalized 候选金额时，卡片应能预填金额和客户；正式提交的
    # evidence 消费仍由 `_usable_evidence_items` 限定在 confirmed/reviewed。
    draft_prefill_evidence_item = primary_evidence_item or next(
        (
            item
            for item in _mapping_list(precheck.get("ocr_evidence_items"))
            if item.get("evidence_status") in {"pending_confirmation", "review_recommended"}
        ),
        {},
    )
    evidence_blocking_codes = _string_list(precheck.get("blocking_codes"))
    existing_amount_minor = _int_value(existing_ticket.get("amount_minor")) or 0
    evidence_amount_minor = _amount_minor_from_usable_evidence_items(precheck)
    draft_prefill_amount_minor = _amount_minor_from_evidence(draft_prefill_evidence_item)
    requested_amount_minor = _positive_int_value(amount_minor) if amount_minor_provided else None
    amount_manually_saved = bool(existing_workflow_context.get("draft_amount_manually_saved"))
    description_manually_saved = bool(
        existing_workflow_context.get("draft_description_manually_saved")
    )
    next_amount_manually_saved = amount_manually_saved or requested_amount_minor is not None
    next_description_manually_saved = description_manually_saved or purpose_description_provided
    if requested_amount_minor is not None:
        resolved_amount_minor = requested_amount_minor
    elif amount_manually_saved and existing_amount_minor > 0:
        resolved_amount_minor = existing_amount_minor
    else:
        resolved_amount_minor = (
            evidence_amount_minor or draft_prefill_amount_minor or existing_amount_minor
        )

    if purpose_description_provided:
        resolved_purpose_description = _nullable_str(purpose_description)
    else:
        resolved_purpose_description = _nullable_str(
            existing_workflow_context.get("purpose_description")
        )
    current_ticket_version = _int_value(existing_ticket.get("ticket_version")) or 1
    next_ticket_version = current_ticket_version + 1 if bump_version else current_ticket_version
    resolved_approval_request_instance_id = approval_request_instance_id or _nullable_str(
        existing_workflow_context.get("approval_request_instance_id")
    )
    ocr_evidence_warnings = _draft_ocr_evidence_warnings(
        precheck=precheck,
        duplicate_claim_summary=duplicate_claim_summary,
    )
    resolved_currency = (
        _nullable_str(draft_prefill_evidence_item.get("currency"))
        or _nullable_str(existing_ticket.get("currency"))
        or "EUR"
    )
    draft_missing_fields = _draft_missing_fields(
        purpose_description=resolved_purpose_description,
        amount_minor=resolved_amount_minor,
        ticket_type=ticket_type,
        currency=resolved_currency,
        evidence_item=draft_prefill_evidence_item,
        evidence_blocking_codes=evidence_blocking_codes,
    )
    # draft 主表只保留“申请页可编辑主字段 + confirmed / reviewed 主字段”。
    # Review 字段是申请人草稿确认值，不回写 OCR confirmed_values；非 ready OCR
    # 的原始状态和原因仍放在 workflow_context，避免把 OCR 失败事实抹掉。
    return {
        "ticket_id": ticket_id,
        "company_id": auth_context.company_id,
        "ticket_type": ticket_type,
        "source_doc_id": source_file_id,
        "status": APPROVAL_DRAFT_STATUS,
        "current_node": APPROVAL_DRAFT_NODE,
        "applicant_id": _nullable_str(existing_ticket.get("applicant_id"))
        or canonical_auth_user_id(auth_context),
        "amount_minor": resolved_amount_minor or 0,
        "currency": resolved_currency,
        "source_channel": _nullable_str(existing_ticket.get("source_channel"))
        or _source_channel_from_auth(auth_context).value,
        "counterparty_name": _nullable_str(draft_prefill_evidence_item.get("customer_name"))
        or _nullable_str(draft_prefill_evidence_item.get("sender_name"))
        or _nullable_str(draft_prefill_evidence_item.get("supplier_name"))
        or _nullable_str(existing_ticket.get("counterparty_name")),
        "expected_date": _nullable_str(draft_prefill_evidence_item.get("payment_date"))
        or _nullable_str(draft_prefill_evidence_item.get("invoice_date"))
        or _nullable_str(existing_ticket.get("expected_date")),
        "evidence_source_file_ids": list(source_file_ids),
        "ticket_version": next_ticket_version,
        "locale": locale,
        "approval_intent": approval_intent,
        "purpose_description": resolved_purpose_description,
        "draft_idempotency_key": _nullable_str(
            existing_workflow_context.get("draft_idempotency_key")
        )
        or _draft_idempotency_key(
            company_id=auth_context.company_id,
            source_file_ids=source_file_ids,
            applicant_id=_nullable_str(existing_ticket.get("applicant_id"))
            or canonical_auth_user_id(auth_context),
            approval_intent=approval_intent,
            approval_request_instance_id=resolved_approval_request_instance_id,
        ),
        "approval_request_instance_id": resolved_approval_request_instance_id,
        "duplicate_claim_detected": duplicate_claim_summary.detected,
        "duplicate_claim_candidate_count": duplicate_claim_summary.candidate_count,
        "duplicate_claim_source_file_ids": list(duplicate_claim_summary.source_file_ids),
        "duplicate_claim_scan_truncated": duplicate_claim_summary.scan_truncated,
        "draft_missing_fields": draft_missing_fields,
        "draft_amount_manually_saved": next_amount_manually_saved,
        "draft_description_manually_saved": next_description_manually_saved,
        "ocr_evidence_items": _mapping_list(precheck.get("ocr_evidence_items")),
        "evidence_reviews": _mapping_list(existing_workflow_context.get("evidence_reviews")),
        "ocr_evidence_warnings": ocr_evidence_warnings,
        "ocr_evidence_blocking_codes": evidence_blocking_codes,
        "ocr_evidence_consumer_readiness": _nullable_str(
            precheck.get("consumer_readiness")
        )
        or "ready",
        **external_purchase.external_service_purchase_context_from_payload(existing_workflow_context),
        "updated_at": _now_iso(),
    }


def _persist_draft_payload(
    connection: Connection,
    *,
    company_id: str,
    ticket_payload: Mapping[str, object],
) -> tuple[RowMapping, dict[str, object]]:
    persisted_row = upsert_approval_ticket(
        connection,
        company_id=company_id,
        ticket_payload=ticket_payload,
    )
    append_workflow_context_snapshot(
        connection,
        company_id=company_id,
        ticket_id=str(ticket_payload["ticket_id"]),
        ticket_payload=ticket_payload,
    )
    workflow_context = (
        get_latest_workflow_context_snapshot(
            connection,
            company_id=company_id,
            ticket_id=str(ticket_payload["ticket_id"]),
        )
        or {}
    )
    workflow_context = _persist_extended_draft_workflow_context(
        connection,
        company_id=company_id,
        ticket_id=str(ticket_payload["ticket_id"]),
        ticket_payload=ticket_payload,
        workflow_context=workflow_context,
    )
    return persisted_row, workflow_context

def _persist_extended_draft_workflow_context(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
    ticket_payload: Mapping[str, object],
    workflow_context: Mapping[str, object],
) -> dict[str, object]:
    """追加 draft intake 专属扩展上下文，同时避开超限 workflow_store 文件。"""

    extended_context = {
        str(key): value for key, value in workflow_context.items()
    }
    for key in (
        "approval_request_instance_id",
        "duplicate_claim_detected",
        "duplicate_claim_candidate_count",
        "duplicate_claim_source_file_ids",
        "duplicate_claim_scan_truncated",
        "evidence_reviews",
        *external_purchase.EXTERNAL_SERVICE_PURCHASE_CONTEXT_FIELD_KEYS,
    ):
        if key in ticket_payload:
            extended_context[key] = ticket_payload.get(key)
    if _material_json(extended_context) == _material_json(workflow_context):
        return extended_context

    # workflow_store 已超过 1500 行，草稿扩展字段在 application 层追加快照。
    connection.execute(
        approval_rule_hits.insert().values(
            id=f"rule_hit:{uuid4()}",
            company_id=company_id,
            ticket_id=ticket_id,
            rule_code=_WORKFLOW_CONTEXT_RULE_CODE,
            hit_result="context",
            reason="draft intake extended workflow context snapshot",
            snapshot_json=extended_context,
            created_at=datetime.now(UTC),
        )
    )
    return extended_context


def _replay_submitted_ticket_workflow_context(
    connection: Connection,
    *,
    company_id: str,
    ticket_payload: Mapping[str, object],
    workflow_context: Mapping[str, object],
) -> dict[str, object]:
    """为重复上传命中的非 draft 审批单补齐只读卡片上下文。"""

    context = {str(key): value for key, value in workflow_context.items()}
    source_file_ids = _source_file_ids_from_ticket(ticket_payload, context)
    if not source_file_ids:
        return context

    context.setdefault(
        "approval_intent",
        _approval_intent_from_ticket_type(str(ticket_payload.get("ticket_type"))),
    )
    context.setdefault("evidence_source_file_ids", list(source_file_ids))
    if _mapping_list(context.get("ocr_evidence_items")):
        return context

    # 中文注释：非 draft 分支是只读 replay，不能调用 `_persist_draft_payload`
    # 重新写 workflow_context_snapshot，否则会把“重复上传查看既有审批单”
    # 误记录成一次草稿更新。这里仅用当前 source_file / invoice / OCR record
    # 回填卡片所需 evidence，保证历史 snapshot 缺失时前端仍能展示凭证行。
    precheck = _resolve_draft_ocr_evidence(
        connection,
        company_id=company_id,
        source_file_ids=source_file_ids,
        ticket_type=_nullable_str(ticket_payload.get("ticket_type")),
    )
    blocking_codes = _string_list(precheck.get("blocking_codes"))
    context["evidence_source_file_ids"] = list(source_file_ids)
    context["ocr_evidence_items"] = _mapping_list(precheck.get("ocr_evidence_items"))
    context["ocr_evidence_warnings"] = _string_list(precheck.get("ocr_evidence_warnings"))
    context["ocr_evidence_blocking_codes"] = blocking_codes
    context["ocr_evidence_consumer_readiness"] = (
        _nullable_str(precheck.get("consumer_readiness"))
        or ("blocked" if blocking_codes else "ready")
    )
    return context


def _draft_material_changed(
    *,
    current_ticket: Mapping[str, object],
    current_workflow_context: Mapping[str, object],
    next_ticket_payload: Mapping[str, object],
) -> bool:
    stable_ticket_keys = (
        "amount_minor",
        "currency",
        "counterparty_name",
    )
    workflow_context_keys = (
        "purpose_description",
        "draft_missing_fields",
        "draft_amount_manually_saved",
        "draft_description_manually_saved",
        "ocr_evidence_items",
        "ocr_evidence_warnings",
        "ocr_evidence_blocking_codes",
        "ocr_evidence_consumer_readiness",
        "approval_request_instance_id",
        "duplicate_claim_detected",
        "duplicate_claim_candidate_count",
        "duplicate_claim_source_file_ids",
        "duplicate_claim_scan_truncated",
        "evidence_reviews",
    )
    return any(
        _stable_ticket_material(current_ticket.get(key), key=key)
        != _stable_ticket_material(next_ticket_payload.get(key), key=key)
        for key in stable_ticket_keys
    ) or any(
        _material_json(current_workflow_context.get(key))
        != _material_json(next_ticket_payload.get(key))
        for key in workflow_context_keys
    )


def submit_approval_draft(
    *,
    auth_context: AuthContext,
    ticket_id: str,
    request: ApprovalSubmitDraftRequestContract,
) -> ApprovalWorkflowResponseContract:
    """校验并提交 OCR 审批草稿。"""
    with get_engine().begin() as connection:
        row = get_approval_ticket_row(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="approval draft not found",
            )
        ticket = approval_ticket_row_to_payload(row)
        ticket["applicant_id"] = (
            canonical_company_actor_id(
                connection,
                company_id=auth_context.company_id,
                actor_id=ticket.get("applicant_id"),
            )
            or _nullable_str(ticket.get("applicant_id"))
        )
        workflow_context = (
            get_latest_workflow_context_snapshot(
                connection,
                company_id=auth_context.company_id,
                ticket_id=ticket_id,
            )
            or {}
        )
        ticket.update(workflow_context)
        _assert_can_submit_draft(
            ticket=ticket,
            auth_context=auth_context,
            submitted_ticket_version=request.ticket_version,
        )
        source_file_ids = _source_file_ids_from_ticket(ticket, workflow_context)
        if not source_file_ids:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="approval draft source file is missing",
            )
        precheck = _resolve_ready_ocr_evidence(
            connection,
            company_id=auth_context.company_id,
            source_file_ids=source_file_ids,
            workflow_context=workflow_context,
            ticket_type=str(ticket["ticket_type"]),
        )
        duplicate_claim_summary = _summarize_duplicate_approval_claims(
            connection,
            company_id=auth_context.company_id,
            source_file_ids=source_file_ids,
            current_ticket_id=ticket_id,
        )

    purpose_description = _nullable_str(request.purpose_description) or _nullable_str(
        ticket.get("purpose_description")
    )
    evidence_item = _first_usable_evidence_item(precheck)
    submitted_amount_minor = _positive_int_value(request.amount_minor)
    # 中文注释：Main Chat 提交前可修正金额；后端优先采用正数 `amount_minor`。
    # 未传或非正数时保持旧 draft / confirmed OCR evidence 金额，避免非法输入覆盖可信金额。
    amount_minor = (
        submitted_amount_minor
        or _int_value(ticket.get("amount_minor"))
        or _amount_minor_from_evidence(evidence_item)
    )
    missing_fields = _draft_missing_fields(
        purpose_description=purpose_description,
        amount_minor=amount_minor,
        ticket_type=str(ticket["ticket_type"]),
        evidence_item=evidence_item,
        currency=_nullable_str(ticket.get("currency"))
        or _nullable_str(evidence_item.get("currency"))
        or "EUR",
        evidence_blocking_codes=[],
    )
    if missing_fields:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "reason_code": "approval_draft_missing_fields",
                "missing_fields": missing_fields,
            },
        )

    submit_request_payload = _submit_request_payload(
        ticket=ticket,
        auth_context=auth_context,
        amount_minor=amount_minor or 0,
        purpose_description=purpose_description,
        evidence_item=evidence_item,
        duplicate_claim_summary=duplicate_claim_summary,
    )
    ticket_type = str(ticket["ticket_type"])
    if ticket_type == "external_service_purchase":
        submit_request = ApprovalSubmitExternalServicePurchaseRequestContract.model_validate(
            submit_request_payload
        )
        response = submit_external_service_purchase_approval(
            auth_context=auth_context, request=submit_request
        )
    elif ticket_type == "customer_collection":
        submit_request = ApprovalSubmitCustomerCollectionRequestContract.model_validate(
            submit_request_payload
        )
        response = submit_customer_collection_approval(
            auth_context=auth_context, request=submit_request
        )
    else:
        submit_request = ApprovalSubmitExpenseRequestContract.model_validate(submit_request_payload)
        response = submit_expense_approval(
            auth_context=auth_context, request=submit_request
        )
    promote_reviewed_evidence(auth_context, ticket_id, workflow_context)
    return response


def _resolve_ready_ocr_evidence(
    connection: Connection,
    *,
    company_id: str,
    source_file_ids: Sequence[str],
    workflow_context: Mapping[str, object],
    ticket_type: str,
) -> dict[str, object]:
    precheck = _resolve_ocr_evidence_precheck(
        connection,
        company_id=company_id,
        source_file_ids=source_file_ids,
        ticket_type=ticket_type,
    )
    precheck = _normalize_draft_ocr_evidence_for_review(
        precheck=precheck,
        workflow_context=workflow_context,
        ticket_type=ticket_type,
    )
    blocking_codes = _string_list(precheck.get("blocking_codes"))
    if blocking_codes:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "reason_code": "approval_draft_ocr_not_ready",
                "blocking_codes": blocking_codes,
            },
        )
    return precheck


def _resolve_draft_ocr_evidence(
    connection: Connection,
    *,
    company_id: str,
    source_file_ids: Sequence[str],
    ticket_type: str | None = None,
) -> dict[str, object]:
    precheck = _resolve_ocr_evidence_precheck(
        connection,
        company_id=company_id,
        source_file_ids=source_file_ids,
        ticket_type=ticket_type,
    )
    source_doc_resolution = _mapping(precheck.get("source_doc_resolution")) or {}
    if source_doc_resolution.get("resolved_as") == "legacy_unresolved":
        # 中文注释：draft 创建阶段可以接受“还没有 OCR 发票行”的 source_file，
        # 但不能为根本不存在或不可解析的 source_file_id 创建审批单；否则聊天入口
        # 会绕过上传持久化边界，产生不可追溯的审批草稿。
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "reason_code": "approval_draft_source_file_not_found",
                "source_file_id": source_file_ids[0] if source_file_ids else None,
            },
        )
    return precheck


def _resolve_ocr_evidence_precheck(
    connection: Connection,
    *,
    company_id: str,
    source_file_ids: Sequence[str],
    ticket_type: str | None = None,
) -> dict[str, object]:
    normalized_source_file_ids = _draft_source_file_ids(
        primary_source_file_id=source_file_ids[0] if source_file_ids else None,
        extra_source_file_ids=source_file_ids,
    )
    try:
        precheck = resolve_approval_ocr_evidence(
            connection,
            company_id=company_id,
            source_doc_id=normalized_source_file_ids[0],
            evidence_source_file_ids=normalized_source_file_ids,
            ticket_type=ticket_type,
        )
    except ApprovalEvidenceCrossCompanyError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    return precheck


def _summarize_duplicate_approval_claims(
    connection: Connection,
    *,
    company_id: str,
    source_file_ids: Sequence[str],
    current_ticket_id: str | None,
) -> DuplicateApprovalClaimSummary:
    try:
        return summarize_duplicate_approval_claims(
            connection,
            company_id=company_id,
            source_file_ids=source_file_ids,
            current_ticket_id=current_ticket_id,
        )
    except Exception:
        # 中文注释：重复凭证扫描是风险提示，不是提交正确性的强门禁。
        # 查询异常时不能阻断用户继续创建/提交审批单，但要把扫描不完整暴露给卡片。
        return DuplicateApprovalClaimSummary(
            detected=False,
            candidate_count=0,
            source_file_ids=(),
            scan_truncated=True,
        )


def _draft_ocr_evidence_warnings(
    *,
    precheck: Mapping[str, object],
    duplicate_claim_summary: DuplicateApprovalClaimSummary,
) -> list[str]:
    warnings = _string_list(precheck.get("ocr_evidence_warnings"))
    if duplicate_claim_summary.detected:
        warnings.append(DUPLICATE_CLAIM_WARNING_CODE)
    if duplicate_claim_summary.scan_truncated:
        warnings.append(DUPLICATE_CLAIM_SCAN_TRUNCATED_WARNING_CODE)
    return _dedupe(warnings)


def _normalize_draft_ocr_evidence_for_review(
    *,
    precheck: Mapping[str, object],
    workflow_context: Mapping[str, object],
    ticket_type: str | None = None,
) -> dict[str, object]:
    reviews = _mapping_list(workflow_context.get("evidence_reviews"))
    normalized = normalize_approval_ocr_precheck_for_review(precheck, evidence_reviews=reviews)
    if ticket_type == "external_service_purchase" or _nullable_str(workflow_context.get("approval_intent")) == "external_service_purchase":  # noqa: E501
        return external_purchase.normalize_external_service_purchase_precheck(normalized)
    return normalized

def _upsert_evidence_review_record(
    *,
    existing_reviews: Sequence[Mapping[str, object]],
    review_record: Mapping[str, object],
) -> list[dict[str, object]]:
    source_file_id = _nullable_str(review_record.get("source_file_id"))
    output: list[dict[str, object]] = []
    replaced = False
    for review in existing_reviews:
        if _nullable_str(review.get("source_file_id")) == source_file_id:
            output.append({str(key): value for key, value in review_record.items()})
            replaced = True
        else:
            output.append({str(key): value for key, value in review.items()})
    if not replaced:
        output.append({str(key): value for key, value in review_record.items()})
    return output


def _usable_evidence_items(precheck: Mapping[str, object]) -> list[dict[str, object]]:
    # 中文注释：`reviewed` 是申请人在审批草稿里手工核实后的字段，只对审批草稿
    # 可消费；它不改变 OCR checker 的 FAIL/WARN 结论，也不会写回 OCR confirmed。
    return [
        item
        for item in _mapping_list(precheck.get("ocr_evidence_items"))
        if item.get("evidence_status") in {"confirmed", "reviewed"}
    ]


def _first_usable_evidence_item_or_none(
    precheck: Mapping[str, object],
) -> dict[str, object] | None:
    for item in _usable_evidence_items(precheck):
        return item
    return None


def _first_usable_evidence_item(precheck: Mapping[str, object]) -> dict[str, object]:
    item = _first_usable_evidence_item_or_none(precheck)
    if item is not None:
        return item
    return {}


def _first_evidence_item(precheck: Mapping[str, object]) -> dict[str, object]:
    for item in _mapping_list(precheck.get("ocr_evidence_items")):
        return item
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "reason_code": "approval_draft_ocr_not_ready",
            "blocking_codes": ["ocr_evidence_missing_source_file"],
        },
    )


def _assert_can_submit_draft(
    *,
    ticket: Mapping[str, object],
    auth_context: AuthContext,
    submitted_ticket_version: int,
) -> None:
    _assert_can_edit_draft(
        ticket=ticket,
        auth_context=auth_context,
        submitted_ticket_version=submitted_ticket_version,
        actor_mismatch_message="only applicant can submit approval draft",
    )


def _assert_can_edit_draft(
    *,
    ticket: Mapping[str, object],
    auth_context: AuthContext,
    submitted_ticket_version: int,
    actor_mismatch_message: str,
) -> None:
    if _nullable_str(ticket.get("status")) != APPROVAL_DRAFT_STATUS:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="approval draft is no longer editable",
        )
    # 读取阶段已归一 Teams/Desktop actor alias，避免同一申请人跨端编辑被误判。
    if not matches_auth_actor(auth_context, ticket.get("applicant_id")):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=actor_mismatch_message,
        )
    current_ticket_version = _int_value(ticket.get("ticket_version")) or 1
    if submitted_ticket_version != current_ticket_version:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "reason_code": APPROVAL_TICKET_VERSION_CONFLICT_REASON,
                "message": "approval draft has been updated, please reload latest draft",
                "ticket_id": _nullable_str(ticket.get("ticket_id")),
                "submitted_ticket_version": submitted_ticket_version,
                "current_ticket_version": current_ticket_version,
            },
        )
    if _nullable_str(ticket.get("ticket_type")) not in {
        "expense", "external_service_purchase", "customer_collection"
    }:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="approval draft type is not supported for OCR intake",
        )


def _submit_request_payload(
    *,
    ticket: Mapping[str, object],
    auth_context: AuthContext,
    amount_minor: int,
    purpose_description: str | None,
    evidence_item: Mapping[str, object],
    duplicate_claim_summary: DuplicateApprovalClaimSummary,
) -> dict[str, object]:
    source_file_ids = _source_file_ids_from_ticket(ticket, ticket)
    source_file_id = source_file_ids[0] if source_file_ids else ""
    # 正式提交只从已落库 draft 和 confirmed/reviewed evidence 取值。
    payload: dict[str, object] = {
        "ticket_id": _nullable_str(ticket.get("ticket_id")) or "",
        "source_doc_id": source_file_id,
        "amount_minor": amount_minor,
        "currency": _nullable_str(ticket.get("currency"))
        or _nullable_str(evidence_item.get("currency"))
        or "EUR",
        "locale": _nullable_str(ticket.get("locale")) or "en-US",
        "source_channel": _source_channel_from_auth(auth_context),
        # 延续 canonical applicant_id，避免跨端身份键分叉。
        "applicant_id": canonical_auth_user_id(auth_context),
        "verification_status": VerificationStatus.PASS,
        "evidence_source_file_ids": source_file_ids or [source_file_id],
        "counterparty_name": _nullable_str(ticket.get("counterparty_name"))
        or _nullable_str(evidence_item.get("customer_name"))
        or _nullable_str(evidence_item.get("sender_name"))
        or _nullable_str(evidence_item.get("supplier_name")),
        "expected_date": _nullable_str(ticket.get("expected_date"))
        or _nullable_str(evidence_item.get("payment_date"))
        or _nullable_str(evidence_item.get("invoice_date")),
        "risk_tags": [DUPLICATE_CLAIM_WARNING_CODE]
        if duplicate_claim_summary.detected
        else [],
        "missing_fields": [],
    }
    ticket_type = _nullable_str(ticket.get("ticket_type"))
    if ticket_type in {"external_service_purchase", "customer_collection"}:
        # 中文注释：外采与回款提交草稿默认直入财务节点；回款金额超过阈值时由状态机升级。
        payload["requires_department_review"] = False
    if ticket_type == "external_service_purchase":
        # 中文注释：外采草稿的收款账户与合同报价字段只进入 workflow context，
        # 不污染回款审批的应收核销语义。
        payload["is_first_payee"] = False
        payload["is_account_changed"] = False
        payload["has_budget_anomaly"] = False
        payload.update(external_purchase.external_service_purchase_context_from_payload(ticket))
    elif ticket_type != "customer_collection":
        payload["requires_department_review"] = True
    if purpose_description is not None:
        payload["purpose_description"] = purpose_description
    return payload


def _draft_response(
    *,
    ticket_payload: Mapping[str, object],
    workflow_context: Mapping[str, object],
    message: str,
) -> ApprovalDraftIntakeResponseContract:
    return ApprovalDraftIntakeResponseContract(
        accepted=True,
        message=message,
        ticket=_to_approval_ticket_contract(ticket_payload),
        workflow_context={str(key): value for key, value in workflow_context.items()},
    )


def _draft_idempotency_key(
    *,
    company_id: str,
    source_file_ids: Sequence[str],
    applicant_id: str,
    approval_intent: str,
    approval_request_instance_id: str | None = None,
) -> str:
    material_parts = [company_id, "\x1e".join(source_file_ids), applicant_id, approval_intent]
    if approval_request_instance_id is not None:
        material_parts.append(approval_request_instance_id)
    material = "\x1f".join(material_parts)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]


def _normalize_approval_request_instance_id(value: object) -> str | None:
    text = _nullable_str(value)
    if text is None:
        return None
    if _APPROVAL_REQUEST_INSTANCE_RE.fullmatch(text):
        return text
    # 中文注释：实例键来自运行时消息 ID / runId，原则上不是用户输入；
    # 仍对异常字符做哈希收敛，避免把过长或含分隔符的原文写入 idempotency material。
    return f"runhash_{hashlib.sha256(text.encode('utf-8')).hexdigest()[:24]}"


def _draft_source_file_ids(
    *,
    primary_source_file_id: str | None,
    extra_source_file_ids: Sequence[str] | None,
) -> tuple[str, ...]:
    source_file_ids: list[str] = []
    for candidate in [primary_source_file_id, *(extra_source_file_ids or [])]:
        value = _nullable_str(candidate)
        if value is None or value in source_file_ids:
            continue
        source_file_ids.append(value)
    if not source_file_ids:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="source_file_id is required",
        )
    return tuple(source_file_ids)


def _source_file_ids_from_ticket(
    ticket: Mapping[str, object],
    workflow_context: Mapping[str, object],
) -> tuple[str, ...]:
    source_file_ids: list[str] = []
    for candidate in [
        _nullable_str(ticket.get("source_doc_id")),
        *_string_list(ticket.get("evidence_source_file_ids")),
        *_string_list(workflow_context.get("evidence_source_file_ids")),
    ]:
        value = _nullable_str(candidate)
        if value is None or value in source_file_ids:
            continue
        source_file_ids.append(value)
    return tuple(source_file_ids)


def _ticket_type_from_intent(approval_intent: str) -> str:
    return {
        "external_service_purchase": "external_service_purchase",
        "customer_collection": "customer_collection",
    }.get(approval_intent, "expense")


def _approval_intent_from_ticket_type(ticket_type: str) -> str:
    return _ticket_type_from_intent(ticket_type)


def _draft_missing_fields(
    *,
    purpose_description: str | None,
    amount_minor: int | None,
    ticket_type: str,
    currency: str | None,
    evidence_item: Mapping[str, object],
    evidence_blocking_codes: Sequence[str],
) -> list[str]:
    missing_fields: list[str] = []
    if evidence_blocking_codes:
        missing_fields.append("ocr_evidence")
    if purpose_description is None:
        missing_fields.append("purpose_description")
    if amount_minor is None or amount_minor <= 0:
        missing_fields.append("amount_minor")
    if _nullable_str(currency) is None:
        missing_fields.append("currency")
    if ticket_type == "external_service_purchase" and (
        _nullable_str(evidence_item.get("supplier_name")) is None
    ):
        missing_fields.append("counterparty_name")
    return missing_fields


def _amount_minor_from_evidence(evidence_item: Mapping[str, object]) -> int | None:
    value = evidence_item.get("received_amount") or evidence_item.get("amount_ttc")
    if value is None or isinstance(value, bool):
        return None
    try:
        decimal_value = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    amount_minor = int((decimal_value * Decimal("100")).quantize(Decimal("1"), ROUND_HALF_UP))
    return amount_minor if amount_minor > 0 else None


def _amount_minor_from_usable_evidence_items(precheck: Mapping[str, object]) -> int | None:
    amounts = [
        amount
        for item in _usable_evidence_items(precheck)
        for amount in [_amount_minor_from_evidence(item)]
        if amount is not None
    ]
    if not amounts:
        return None
    return sum(amounts)


def _source_channel_from_auth(auth_context: AuthContext) -> SourceChannel:
    try:
        return SourceChannel(auth_context.channel.value)
    except ValueError:
        return SourceChannel.DESKTOP
