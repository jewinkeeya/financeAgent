"""审批 API 应用服务层：校验上下文、调用审批状态机并落库响应。"""

# ruff: noqa: I001
from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application import approval_external_service_purchase as external_purchase
from keeya_api.application.approval_collection_precheck import append_collection_receivable_precheck
from keeya_api.application.approval_detail_actions import build_detail_action_context
from keeya_api.application.approval_evidence import (
    append_evidence_precheck_rule_hit,
    build_application_action_log,
    merge_string_values,
    prepare_approval_evidence_precheck,
    resolve_detail_evidence_context,
)
from keeya_api.application.approval_mail_delivery import dispatch_approval_email_notifications
from keeya_api.application.approval_notification_planner import (
    build_approval_node_email_notifications,
)
from keeya_api.application.approval_ocr_evidence_review import (
    normalize_approval_ocr_precheck_for_review,
)
from keeya_api.application.approval_realtime import approval_realtime_hub
from keeya_api.application.approval_response_mapper import (
    datetime_to_iso as _datetime_to_iso,
    mapping as _mapping,
    mapping_list as _mapping_list,
    nullable_str as _nullable_str,
    string_list as _string_list,
    to_action_log_contract as _to_action_log_contract,
    to_approval_ticket_contract as _to_approval_ticket_contract,
    to_notification_plans as _to_notification_plans,
    to_rule_hit_contract as _to_rule_hit_contract,
    to_state_transition_contract as _to_state_transition_contract,
)
from keeya_api.application.approval_teams_sync import (
    refresh_team_bot_approval_card_for_ticket,
)
from keeya_api.application.approval_timeline_context import (
    build_timeline_actor_labels,
    resolve_timeline_user_labels,
)
from keeya_api.application.verifier.sync_gate import evaluate_sync_verifier_gate
from keeya_api.auth.actor_identity import (
    canonical_auth_user_id,
    canonical_company_actor_id,
    matches_any_auth_actor,
    matches_auth_actor,
)
from keeya_api.infra.approval_list_store import (
    SOFT_DELETED_DRAFT_APPROVAL_STATUS,
    list_approval_ticket_page,
)
from keeya_api.infra.approval_workflow_store import (
    append_workflow_context_snapshot,
    approval_ticket_row_to_payload,
    get_approval_ticket_row,
    get_latest_workflow_context_snapshot,
    insert_approval_action_log,
    insert_approval_rule_hits,
    list_approval_action_logs,
    list_approval_rule_hits,
    list_latest_workflow_context_snapshots,
    upsert_approval_ticket,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.prd09_intake_store import create_approved_approval_prd09_intake
from keeya_api.infra.telemetry import (
    log_backend_task_lifecycle_events,
    normalize_backend_task_role,
)
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ApprovalApproveRequestContract,
    ApprovalCloseRequestContract,
    ApprovalListScope,
    ApprovalRejectRequestContract,
    ApprovalReturnRequestContract,
    ApprovalSubmitCustomerCollectionRequestContract,
    ApprovalSubmitExpenseRequestContract,
    ApprovalSubmitExternalServicePurchaseRequestContract,
    ApprovalSupplementRequestContract,
    ApprovalTicketDetailResponseContract,
    ApprovalTicketListItemContract,
    ApprovalTicketListResponseContract,
    ApprovalWorkflowResponseContract,
)
from keeya_domain import AppRole, Channel, SourceChannel
from keeya_skills.context import SkillContext

logger = logging.getLogger(__name__)

EXPENSE_TICKET_TYPE = "expense"
EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE = "external_service_purchase"
CUSTOMER_COLLECTION_TICKET_TYPE = "customer_collection"
_TECHNICAL_DISPLAY_PREFIXES = (
    "approval_",
    "doc-",
    "file_",
    "invoice_",
    "job_",
    "source-",
    "user_",
)
_UUID_DISPLAY_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

APPROVAL_MODULE_NAME = "approval"
SUBMIT_EXPENSE_APPROVAL_TOOL_NAME = "submit_expense"
SUBMIT_EXTERNAL_SERVICE_PURCHASE_APPROVAL_TOOL_NAME = "submit_external_service_purchase"
SUBMIT_CUSTOMER_COLLECTION_APPROVAL_TOOL_NAME = "submit_customer_collection"
SUPPLEMENT_APPROVAL_TOOL_NAME = "supplement_expense"
APPROVE_APPROVAL_TOOL_NAME = "approve_request"
REJECT_APPROVAL_TOOL_NAME = "reject_request"
RETURN_APPROVAL_TOOL_NAME = "return_for_supplement"
CLOSE_APPROVAL_TOOL_NAME = "close_approval"
TICKET_VERSION_CONFLICT_REASON_CODE = "approval_ticket_version_conflict"


def submit_expense_approval(
    *,
    auth_context: AuthContext,
    request: ApprovalSubmitExpenseRequestContract,
) -> ApprovalWorkflowResponseContract:
    """提交报销审批，固定 expense ticket_type 后进入统一提交链路。"""
    return _submit_approval(
        auth_context=auth_context,
        request=request,
        tool_name=SUBMIT_EXPENSE_APPROVAL_TOOL_NAME,
        ticket_type=EXPENSE_TICKET_TYPE,
    )


def submit_external_service_purchase_approval(
    *,
    auth_context: AuthContext,
    request: ApprovalSubmitExternalServicePurchaseRequestContract,
) -> ApprovalWorkflowResponseContract:
    """提交外部服务购买审批，固定 ticket_type 后进入统一提交链路。"""
    return _submit_approval(
        auth_context=auth_context,
        request=request,
        tool_name=SUBMIT_EXTERNAL_SERVICE_PURCHASE_APPROVAL_TOOL_NAME,
        ticket_type=EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE,
    )


def submit_customer_collection_approval(
    *,
    auth_context: AuthContext,
    request: ApprovalSubmitCustomerCollectionRequestContract,
) -> ApprovalWorkflowResponseContract:
    """提交回款审批，固定 tool/ticket_type 后复用统一审批提交流程。"""
    return _submit_approval(
        auth_context=auth_context,
        request=request,
        tool_name=SUBMIT_CUSTOMER_COLLECTION_APPROVAL_TOOL_NAME,
        ticket_type=CUSTOMER_COLLECTION_TICKET_TYPE,
    )


def _submit_approval(
    *,
    auth_context: AuthContext,
    request: (
        ApprovalSubmitExpenseRequestContract
        | ApprovalSubmitExternalServicePurchaseRequestContract
        | ApprovalSubmitCustomerCollectionRequestContract
    ),
    tool_name: str,
    ticket_type: str,
) -> ApprovalWorkflowResponseContract:
    """处理“审批提交”公共编排逻辑。
    Args:
        auth_context: 当前鉴权上下文。
        request: 提交请求。
        tool_name: 技能函数名（如 submit_expense）。
        ticket_type: 强制写入的审批单类型。
    Returns:
        ApprovalWorkflowResponseContract: 审批状态机处理后的统一响应。
    """
    # 申请人必须与当前登录操作者一致，避免“代他人提交”绕过权限边界。
    # 中文注释：提交入口把“申请人”归一到 canonical user_id。
    # 这样同一用户从 Teams / Desktop 切换后，审批单主表里的 applicant_id
    # 不会随端口变化而漂移；若请求体里显式传了 applicant_id，也只允许命中
    # 当前 auth_context 的同人 alias 集合，避免借由手填 applicant_id 越权代提。
    applicant_id = request.applicant_id or canonical_auth_user_id(auth_context)
    if not matches_auth_actor(auth_context, applicant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="applicant_id must match auth actor identity",
        )
    arguments = request.model_dump(exclude_none=True)
    # 提交类型由路由入口决定，禁止由客户端请求体覆盖，避免跨流程串单。
    arguments["ticket_type"] = ticket_type
    arguments["applicant_id"] = applicant_id
    if request.source_channel is None:
        arguments["source_channel"] = auth_context.channel.value
    else:
        arguments["source_channel"] = request.source_channel.value
    precheck = prepare_approval_evidence_precheck(
        auth_context=auth_context,
        source_doc_id=arguments.get("source_doc_id"),
        evidence_source_file_ids=arguments.get("evidence_source_file_ids"),
        action="submit",
        ticket_type=ticket_type,
    )
    precheck = _normalize_draft_submit_ocr_precheck_for_review(
        auth_context=auth_context,
        ticket_id=request.ticket_id,
        precheck=precheck,
    )
    if ticket_type == EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE:
        arguments, precheck = external_purchase.enrich_external_service_purchase_submission(
            company_id=auth_context.company_id, arguments=arguments, precheck=precheck
        )
    arguments["evidence_source_file_ids"] = precheck["evidence_source_file_ids"]
    blocking_codes = _string_list(precheck.get("blocking_codes"))
    if blocking_codes:
        # 中文注释：OCR 只是审批单提交前的证据解析服务。未确认、失败或缺少核心字段的
        # OCR 证据必须停留在审批单确认页由申请人处理；不能为了复用审批补件状态而
        # 创建 pending_supplemental 审批单，否则会把“提交前材料确认”和“审批后补件”
        # 两个业务阶段混在一起。
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "reason_code": "approval_ocr_evidence_not_ready",
                "message": "OCR evidence must be confirmed before submitting approval.",
                "blocking_codes": blocking_codes,
                "warning_codes": _string_list(precheck.get("warning_codes")),
                "consumer_readiness": (
                    _nullable_str(precheck.get("consumer_readiness")) or "blocked"
                ),
                "evidence_source_file_ids": _string_list(
                    precheck.get("evidence_source_file_ids")
                ),
                "ocr_evidence_items": _mapping_list(precheck.get("ocr_evidence_items")),
                "source_doc_resolution": (
                    _mapping(precheck.get("source_doc_resolution")) or {}
                ),
            },
        )
    result = dispatch_tool_call(
        tool_name,
        _build_skill_context(auth_context, locale=request.locale),
        arguments,
    )
    payload = append_evidence_precheck_rule_hit(
        result.payload,
        precheck=precheck,
        auth_context=auth_context,
        action="submit",
    )
    payload = append_collection_receivable_precheck(
        payload, arguments=arguments, precheck=precheck, ticket_type=ticket_type
    )
    return _persist_and_build_workflow_response(
        auth_context=auth_context,
        payload=payload,
        tool_name=tool_name,
    )


def _normalize_draft_submit_ocr_precheck_for_review(
    *,
    auth_context: AuthContext,
    ticket_id: str,
    precheck: Mapping[str, object],
) -> dict[str, object]:
    """仅对已存在的审批草稿提交应用 Review 非阻断语义。"""

    with get_engine().begin() as connection:
        draft_row = get_approval_ticket_row(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        if draft_row is None or str(draft_row["status"]) != "draft":
            return dict(precheck)
        workflow_context = (
            get_latest_workflow_context_snapshot(
                connection,
                company_id=auth_context.company_id,
                ticket_id=ticket_id,
            )
            or {}
        )

    # 中文注释：正式 submit route 仍保留原始 OCR hard gate；只有从 draft 卡片进入
    # 的提交流程才允许把 FAIL / WARN / 缺核心字段降级为人工 Review 风险。
    # 这样不会放宽外部直接调用正式审批 submit API 的资料可信边界。
    return normalize_approval_ocr_precheck_for_review(
        precheck,
        evidence_reviews=_mapping_list(workflow_context.get("evidence_reviews")),
    )


def _normalize_detail_evidence_context_for_review(
    *,
    evidence_context: Mapping[str, object],
    workflow_context: Mapping[str, object],
) -> dict[str, object]:
    """审批详情回源时也套用草稿 Review 字段。"""

    evidence_items = _mapping_list(evidence_context.get("ocr_evidence_items"))
    raw_warning_codes = [
        *_string_list(evidence_context.get("ocr_evidence_warnings")),
        *[
            code
            for item in evidence_items
            for code in _string_list(item.get("warning_codes"))
        ],
    ]
    raw_blocking_codes = [
        code for item in evidence_items for code in _string_list(item.get("blocking_codes"))
    ]
    normalized_precheck = normalize_approval_ocr_precheck_for_review(
        {
            **{str(key): value for key, value in evidence_context.items()},
            "ocr_evidence_items": evidence_items,
            "ocr_evidence_warnings": list(dict.fromkeys(raw_warning_codes)),
            "warning_codes": list(dict.fromkeys(raw_warning_codes)),
            "blocking_codes": list(dict.fromkeys(raw_blocking_codes)),
        },
        evidence_reviews=_mapping_list(workflow_context.get("evidence_reviews")),
    )
    # 中文注释：detail API 会用实时 resolver 覆盖 workflow_context；如果这里不重新
    # 应用 evidence_reviews，Main Chat 回源刷新后会把用户刚 Review 的金额/币种清空。
    return {
        **{str(key): value for key, value in evidence_context.items()},
        "ocr_evidence_items": _mapping_list(normalized_precheck.get("ocr_evidence_items")),
        "ocr_evidence_warnings": _string_list(normalized_precheck.get("ocr_evidence_warnings")),
        "ocr_evidence_blocking_codes": _string_list(normalized_precheck.get("blocking_codes")),
        "ocr_evidence_consumer_readiness": _nullable_str(
            normalized_precheck.get("consumer_readiness")
        )
        or "ready",
    }


def supplement_expense_approval(
    *,
    auth_context: AuthContext,
    ticket_id: str,
    request: ApprovalSupplementRequestContract,
) -> ApprovalWorkflowResponseContract:
    """处理“补充材料”用例。
    Args:
        auth_context: 当前鉴权上下文。
        ticket_id: 审批单 ID。
        request: 补件请求。
    Returns:
        ApprovalWorkflowResponseContract: 补件动作执行后的响应。
    """
    ticket = _load_ticket_with_context(company_id=auth_context.company_id, ticket_id=ticket_id)
    _assert_ticket_version_matches(
        ticket=ticket,
        auth_context=auth_context,
        submitted_ticket_version=request.ticket_version,
        action="approval.supplement",
    )
    _assert_can_supplement(ticket=ticket, auth_context=auth_context)
    next_ticket_version = _next_ticket_version(ticket)
    material_change_summary = _build_material_change_summary(request=request)
    material_updated_at = _now_iso()
    submitted_amount_minor = request.amount_minor
    submitted_purpose = _nullable_str(request.purpose_description)
    if request.amount_minor is not None:
        if submitted_amount_minor is None or submitted_amount_minor <= 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="supplement amount must be greater than 0",
            )
        ticket["amount_minor"] = submitted_amount_minor
    if "purpose_description" in request.model_fields_set:
        if submitted_purpose is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="supplement purpose description is required",
            )
        ticket["purpose_description"] = submitted_purpose
    ticket["ticket_version"] = next_ticket_version
    ticket["last_material_updated_by"] = auth_context.actor_id
    ticket["last_material_updated_at"] = material_updated_at
    ticket["last_material_change_summary"] = material_change_summary
    ticket["last_supplement_items"] = list(request.supplement_items)
    merged_evidence_ids = merge_string_values(
        ticket.get("evidence_source_file_ids"),
        request.evidence_source_file_ids,
    )
    precheck = prepare_approval_evidence_precheck(
        auth_context=auth_context,
        source_doc_id=ticket.get("source_doc_id"),
        evidence_source_file_ids=merged_evidence_ids,
        action="supplement",
    )
    ticket["evidence_source_file_ids"] = _string_list(precheck.get("evidence_source_file_ids"))
    if _string_list(precheck.get("blocking_codes")):
        # 补件必须重新校验当前 ticket 已绑定的 OCR evidence，即使本次请求
        # 没有重复传 source_file id。否则申请人只补普通字段就能绕过未确认/失败/缺字段
        # 的 OCR 证据，把审批恢复到对应审批节点的待处理状态。
        ticket["status"] = "pending_supplemental"
        ticket["current_node"] = "applicant_supplement"
        blocked_payload = append_evidence_precheck_rule_hit(
            {
                "message": "supplement material requires usable OCR evidence",
                "result_status": "ok",
                "ticket": ticket,
                "action_log": build_application_action_log(
                    ticket=ticket,
                    auth_context=auth_context,
                    action="expense.supplement",
                    comment="OCR evidence is not ready for approval precheck",
                ),
                "rule_hits": [],
                "notifications": [],
            },
            precheck=precheck,
            auth_context=auth_context,
            action="supplement",
        )
        response = _persist_and_build_workflow_response(
            auth_context=auth_context,
            payload=blocked_payload,
            tool_name=SUPPLEMENT_APPROVAL_TOOL_NAME,
        )
        _publish_material_updated_event(
            auth_context=auth_context,
            ticket_id=response.ticket.id,
            ticket_version=response.ticket.ticket_version,
            updated_at=material_updated_at,
            change_summary=material_change_summary,
        )
        return response

    result = dispatch_tool_call(
        "supplement_expense",
        _build_skill_context(auth_context, locale=_nullable_str(ticket.get("locale"))),
        {
            "ticket": ticket,
            "supplement_items": request.supplement_items,
        },
    )
    payload: Mapping[str, object] = result.payload
    payload = append_evidence_precheck_rule_hit(
        result.payload,
        precheck=precheck,
        auth_context=auth_context,
        action="supplement",
    )
    response = _persist_and_build_workflow_response(
        auth_context=auth_context,
        payload=payload,
        tool_name=SUPPLEMENT_APPROVAL_TOOL_NAME,
    )
    _publish_material_updated_event(
        auth_context=auth_context,
        ticket_id=response.ticket.id,
        ticket_version=response.ticket.ticket_version,
        updated_at=material_updated_at,
        change_summary=material_change_summary,
    )
    return response


def approve_expense_approval(
    *,
    auth_context: AuthContext,
    ticket_id: str,
    request: ApprovalApproveRequestContract,
) -> ApprovalWorkflowResponseContract:
    """处理“审批通过”用例。
    Args:
        auth_context: 当前鉴权上下文。
        ticket_id: 审批单 ID。
        request: 审批通过请求。
    Returns:
        ApprovalWorkflowResponseContract: 节点推进后的响应。
    """
    ticket = _load_ticket_with_context(company_id=auth_context.company_id, ticket_id=ticket_id)
    _assert_ticket_version_matches(
        ticket=ticket,
        auth_context=auth_context,
        submitted_ticket_version=request.ticket_version,
        action="approval.approve",
    )
    _assert_can_decide(ticket=ticket, auth_context=auth_context, action="approval.approve")
    _assert_verifier_allows_approval_decision(
        auth_context=auth_context,
        ticket_id=ticket_id,
        operation="approve_request",
    )

    arguments = request.model_dump(exclude_none=True)
    arguments["ticket"] = ticket
    result = dispatch_tool_call(
        "approve_request",
        _build_skill_context(auth_context, locale=_nullable_str(ticket.get("locale"))),
        arguments,
    )
    return _persist_and_build_workflow_response(
        auth_context=auth_context,
        payload=result.payload,
        tool_name=APPROVE_APPROVAL_TOOL_NAME,
    )


def reject_expense_approval(
    *,
    auth_context: AuthContext,
    ticket_id: str,
    request: ApprovalRejectRequestContract,
) -> ApprovalWorkflowResponseContract:
    """处理“审批驳回”用例。
    Args:
        auth_context: 当前鉴权上下文。
        ticket_id: 审批单 ID。
        request: 驳回请求。
    Returns:
        ApprovalWorkflowResponseContract: 驳回动作执行后的响应。
    """
    ticket = _load_ticket_with_context(company_id=auth_context.company_id, ticket_id=ticket_id)
    _assert_ticket_version_matches(
        ticket=ticket,
        auth_context=auth_context,
        submitted_ticket_version=request.ticket_version,
        action="approval.reject",
    )
    _assert_can_decide(ticket=ticket, auth_context=auth_context, action="approval.reject")
    _assert_verifier_allows_approval_decision(
        auth_context=auth_context,
        ticket_id=ticket_id,
        operation="reject_request",
    )
    result = dispatch_tool_call(
        "reject_request",
        _build_skill_context(auth_context, locale=_nullable_str(ticket.get("locale"))),
        {
            "ticket": ticket,
            "comment": request.comment,
        },
    )
    return _persist_and_build_workflow_response(
        auth_context=auth_context,
        payload=result.payload,
        tool_name=REJECT_APPROVAL_TOOL_NAME,
    )


def return_expense_approval_for_supplement(
    *,
    auth_context: AuthContext,
    ticket_id: str,
    request: ApprovalReturnRequestContract,
) -> ApprovalWorkflowResponseContract:
    """处理“退回补件”用例。
    Args:
        auth_context: 当前鉴权上下文。
        ticket_id: 审批单 ID。
        request: 退回补件请求。
    Returns:
        ApprovalWorkflowResponseContract: 退回补件动作执行后的响应。
    """
    ticket = _load_ticket_with_context(company_id=auth_context.company_id, ticket_id=ticket_id)
    _assert_ticket_version_matches(
        ticket=ticket,
        auth_context=auth_context,
        submitted_ticket_version=request.ticket_version,
        action="approval.return",
    )
    _assert_can_decide(ticket=ticket, auth_context=auth_context, action="approval.return")
    _assert_verifier_allows_approval_decision(
        auth_context=auth_context,
        ticket_id=ticket_id,
        operation="return_for_supplement",
    )
    result = dispatch_tool_call(
        "return_for_supplement",
        _build_skill_context(auth_context, locale=_nullable_str(ticket.get("locale"))),
        {
            "ticket": ticket,
            "comment": request.comment,
            "missing_fields": request.missing_fields or [],
            "return_target_node": request.return_target_node,
        },
    )
    return _persist_and_build_workflow_response(
        auth_context=auth_context,
        payload=result.payload,
        tool_name=RETURN_APPROVAL_TOOL_NAME,
    )


def close_expense_approval(
    *,
    auth_context: AuthContext,
    ticket_id: str,
    request: ApprovalCloseRequestContract,
) -> ApprovalWorkflowResponseContract:
    """处理“审批归档”用例。
    Args:
        auth_context: 当前鉴权上下文。
        ticket_id: 审批单 ID。
        request: 归档请求。
    Returns:
        ApprovalWorkflowResponseContract: 归档动作执行后的响应。
    """
    ticket = _load_ticket_with_context(company_id=auth_context.company_id, ticket_id=ticket_id)
    _assert_can_close(ticket=ticket, auth_context=auth_context)

    result = dispatch_tool_call(
        "close_approval",
        _build_skill_context(auth_context, locale=_nullable_str(ticket.get("locale"))),
        {
            "ticket": ticket,
            "comment": request.comment,
        },
    )
    return _persist_and_build_workflow_response(
        auth_context=auth_context,
        payload=result.payload,
        tool_name=CLOSE_APPROVAL_TOOL_NAME,
    )


def list_approval_tickets(
    *,
    auth_context: AuthContext,
    page: int,
    page_size: int,
    scope: ApprovalListScope,
    search: str | None,
) -> ApprovalTicketListResponseContract:
    """读取 Approvals 列表页的审批单摘要。

    AI 编辑注释：列表接口是审批对象 read model，只做可见审批单的分页摘要。
    它不返回可直接执行审批动作的 token，也不把详情页的规则命中、时间线和评论
    全量展开，确保用户仍需进入详情页后才能基于完整上下文做通过/驳回/退回决策。
    """
    with get_engine().begin() as connection:
        rows, total = list_approval_ticket_page(
            connection,
            actor_id=auth_context.actor_id,
            company_id=auth_context.company_id,
            page=page,
            page_size=page_size,
            role=auth_context.role.value,
            scope=scope,
            search=search,
        )
        # 中文注释：列表页需要 `purpose_description` 等 workflow 摘要字段，但逐条
        # 调 `get_latest_workflow_context_snapshot` 会形成 N+1 查询。这里先按当前页
        # ticket_id 一次批量读取，再按行回填，避免远程数据库往返把列表首屏拖到秒级。
        workflow_contexts_by_ticket_id = list_latest_workflow_context_snapshots(
            connection,
            company_id=auth_context.company_id,
            ticket_ids=[str(row["id"]) for row in rows],
        )
        items = [
            _to_approval_list_item(
                auth_context=auth_context,
                row=row,
                workflow_context=workflow_contexts_by_ticket_id.get(str(row["id"]), {}),
            )
            for row in rows
        ]

    return ApprovalTicketListResponseContract(
        scope=scope,
        items=items,
        count=len(items),
        total=total,
        page=page,
        page_size=page_size,
    )


def get_expense_approval_detail(
    *,
    auth_context: AuthContext,
    ticket_id: str,
) -> ApprovalTicketDetailResponseContract:
    """查询审批单详情。
    Args:
        auth_context: 当前鉴权上下文。
        ticket_id: 审批单 ID。
    Returns:
        ApprovalTicketDetailResponseContract: 审批单详情聚合结果。
    """
    with get_engine().begin() as connection:
        row = get_approval_ticket_row(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="approval ticket not found",
            )
        ticket = approval_ticket_row_to_payload(row)
        if _nullable_str(ticket.get("status")) == SOFT_DELETED_DRAFT_APPROVAL_STATUS:
            # 草稿删除是软删除，数据库记录仍保留用于审计；
            # 详情读取必须把它当作不存在，避免用户通过旧 URL 继续提交或查看已删除草稿。
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="approval ticket not found",
            )
        # 中文注释：审批单主表里的 applicant_id 可能保留了历史 Teams actor_id。
        # 详情读取阶段统一归一到公司内 canonical user_id，保证同一用户跨端回看、
        # 补件和时间线展示都使用一致身份，不把 Teams 技术标识暴露成权限真相源。
        ticket["applicant_id"] = (
            canonical_company_actor_id(
                connection,
                company_id=auth_context.company_id,
                actor_id=ticket.get("applicant_id"),
            )
            or _nullable_str(ticket.get("applicant_id"))
        )
        if _nullable_str(ticket.get("status")) == "draft" and not matches_auth_actor(
            auth_context,
            ticket.get("applicant_id"),
        ):
            # draft 是申请人提交前的私有草稿，finance/owner 不能像正式审批单
            # 那样通过详情 URL 提前读取。正式提交后再按审批节点和历史动作日志放开回看。
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="only applicant can view approval draft",
            )
        workflow_context = get_latest_workflow_context_snapshot(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        if workflow_context is not None:
            ticket.update(workflow_context)
        # 中文注释：审批详情的可见性现在需要覆盖“我发起的”和“我审批过的”。
        # 因此动作日志要在 `_assert_can_view` 之前读取，供应用层判断历史审批人回看权限；
        # 后面 timeline 本来也会复用同一批日志，避免为同一张单重复再查一次。
        raw_action_logs = list_approval_action_logs(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        action_logs = _canonicalize_action_log_actors(
            connection=connection,
            company_id=auth_context.company_id,
            action_logs=raw_action_logs,
        )
        _assert_can_view(ticket=ticket, auth_context=auth_context, action_logs=action_logs)
        workflow_context = dict(workflow_context or {})
        evidence_context = resolve_detail_evidence_context(
            connection=connection,
            auth_context=auth_context,
            ticket=ticket,
        )
        evidence_context = _normalize_detail_evidence_context_for_review(
            evidence_context=evidence_context,
            workflow_context=workflow_context,
        )
        workflow_context.update(evidence_context)
        workflow_context.update(
            build_detail_action_context(ticket=ticket, auth_context=auth_context)
        )

        timeline_user_ids = [
            user_id
            for user_id in (
                _nullable_str(ticket.get("applicant_id")),
                *[
                    _nullable_str(log.get("approver_id"))
                    for log in action_logs
                ],
            )
            if user_id is not None
        ]
        timeline_user_labels = resolve_timeline_user_labels(
            connection,
            user_ids=timeline_user_ids,
        )
        applicant_label = _nullable_str(workflow_context.get("applicant_label")) or (
            timeline_user_labels.get(_nullable_str(ticket.get("applicant_id")) or "")
        )
        if applicant_label is not None:
            workflow_context.setdefault("applicant_label", applicant_label)
        timeline_actor_labels = build_timeline_actor_labels(
            ticket=ticket,
            action_logs=action_logs,
            applicant_label=applicant_label,
            user_labels_by_id=timeline_user_labels,
        )
        if timeline_actor_labels:
            # 中文注释：detail contract 维持 `workflow_context: dict[str, object]`，
            # 因此把 step -> actor label 的轻量投影挂在这里，避免为了展示名扩共享 contract。
            workflow_context["timeline_actor_labels"] = timeline_actor_labels
        rule_hits = list_approval_rule_hits(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )

    return ApprovalTicketDetailResponseContract(
        ticket=_to_approval_ticket_contract(ticket),
        action_logs=[_to_action_log_contract(row) for row in action_logs],
        rule_hits=[_to_rule_hit_contract(row) for row in rule_hits],
        workflow_context=workflow_context,
    )


def get_approval_ticket_version(*, company_id: str, ticket_id: str) -> int:
    """读取审批单当前并发版本号。"""
    ticket = _load_ticket_with_context(company_id=company_id, ticket_id=ticket_id)
    return _ticket_version(ticket)


def _to_approval_list_item(
    *,
    auth_context: AuthContext,
    row: RowMapping,
    workflow_context: Mapping[str, object],
) -> ApprovalTicketListItemContract:
    """把审批主表行转换为列表摘要契约。"""
    ticket = approval_ticket_row_to_payload(row)
    ticket_id = _nullable_str(ticket.get("ticket_id")) or ""
    route_draft_segment = "/draft" if _nullable_str(ticket.get("status")) == "draft" else ""
    evidence_source_file_ids = _string_list(ticket.get("evidence_source_file_ids"))
    latest_action_at = row.get("latest_action_at")
    reviewed_by_me = bool(row.get("has_actor_action")) or bool(row.get("current_node_role_match"))
    return ApprovalTicketListItemContract(
        ticket=_to_approval_ticket_contract(ticket),
        title=_approval_list_title(ticket=ticket),
        applicant_label=_readable_approval_list_text(row.get("applicant_label")),
        purpose=_approval_list_purpose(ticket=ticket, workflow_context=workflow_context),
        requires_action=bool(row.get("requires_action")),
        submitted_by_me=matches_auth_actor(auth_context, ticket.get("applicant_id")),
        reviewed_by_me=reviewed_by_me,
        terminal_decision=row.get("terminal_decision"),
        evidence_count=len(evidence_source_file_ids),
        rule_hit_count=int(row.get("rule_hit_count") or 0),
        latest_action_at=(
            _datetime_to_iso(latest_action_at) if latest_action_at is not None else None
        ),
        created_at=(
            _nullable_str(ticket.get("created_at")) or _datetime_to_iso(row.get("created_at"))
        ),
        updated_at=(
            _nullable_str(ticket.get("updated_at")) or _datetime_to_iso(row.get("updated_at"))
        ),
        detail_href=(
            f"/app/approvals/{auth_context.role.value}{route_draft_segment}/{ticket_id}"
        ),
    )


def _approval_list_title(*, ticket: Mapping[str, object]) -> str | None:
    """生成审批列表标题摘要。"""
    # 中文注释：标题优先使用真实业务对象名称；如果只有 source_doc_id / draft id
    # 这类技术标识则返回 None，让前端用本地化的类型兜底文案。
    return _readable_approval_list_text(
        ticket.get("counterparty_name")
    ) or _readable_approval_list_text(ticket.get("external_reference"))


def _approval_list_purpose(
    *,
    ticket: Mapping[str, object],
    workflow_context: Mapping[str, object],
) -> str | None:
    """生成审批列表用途摘要。"""
    # 中文注释：purpose_description 存在于工作流快照中，是审批草稿/提交时
    # 用户表达的用途；主表 external_reference 只能作为没有用途描述时的兜底。
    return _readable_approval_list_text(
        workflow_context.get("purpose_description")
    ) or _readable_approval_list_text(ticket.get("external_reference"))


def _readable_approval_list_text(value: object) -> str | None:
    """过滤审批列表中不适合直接展示的内部标识。"""
    text = _nullable_str(value)
    if text is None:
        return None
    normalized = text.strip()
    if not normalized:
        return None
    lower = normalized.lower()
    if lower.startswith(_TECHNICAL_DISPLAY_PREFIXES):
        return None
    if _UUID_DISPLAY_RE.fullmatch(normalized):
        return None
    if len(normalized) > 120:
        return f"{normalized[:117].rstrip()}..."
    return normalized


def _persist_and_build_workflow_response(
    *,
    auth_context: AuthContext,
    payload: Mapping[str, object],
    tool_name: str,
) -> ApprovalWorkflowResponseContract:
    """持久化 Skill 输出并构建 API 响应。
    Args:
        auth_context: 当前鉴权上下文。
        payload: Skill 层返回的结构化结果。
    Returns:
        ApprovalWorkflowResponseContract: 对外稳定的审批工作流响应。
    """
    # Java 语境可类比“异常映射器”：把领域错误类型映射成 HTTP 状态码。
    result_status = _nullable_str(payload.get("result_status")) or "ok"
    message = _nullable_str(payload.get("message")) or "approval workflow handled"

    if result_status == "invalid_input":
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=message)
    if result_status == "invalid_transition":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=message)

    ticket_payload = _mapping(payload.get("ticket"))
    if ticket_payload is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="approval workflow payload missing ticket",
        )
    state_transition_payload = _mapping(payload.get("state_transition"))

    with get_engine().begin() as connection:
        persisted_ticket = upsert_approval_ticket(
            connection,
            company_id=auth_context.company_id,
            ticket_payload=ticket_payload,
        )
        ticket_id = str(persisted_ticket["id"])
        # 审批主表只承载高频主字段；状态机运行时决定过程中的风险标签、补件缺口、
        # resume_node 等上下文统一追加到快照里，避免为了注释任务顺手改 schema。
        append_workflow_context_snapshot(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
            ticket_payload=ticket_payload,
        )

        action_log_payload = _mapping(payload.get("action_log"))
        action_log_row: RowMapping | None = None
        if action_log_payload is not None:
            action_log_row = insert_approval_action_log(
                connection,
                company_id=auth_context.company_id,
                ticket_id=ticket_id,
                action_log_payload=action_log_payload,
            )

        rule_hit_payloads = _mapping_list(payload.get("rule_hits"))
        rule_hit_rows: list[RowMapping] = []
        if rule_hit_payloads:
            rule_hit_rows = insert_approval_rule_hits(
                connection,
                company_id=auth_context.company_id,
                ticket_id=ticket_id,
                rule_hit_payloads=rule_hit_payloads,
            )

        workflow_context = get_latest_workflow_context_snapshot(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        workflow_context = external_purchase.append_external_service_purchase_context_snapshot(connection=connection, company_id=auth_context.company_id, ticket_id=ticket_id, ticket_payload=ticket_payload, workflow_context=workflow_context or {})  # noqa: E501
        if (
            tool_name == APPROVE_APPROVAL_TOOL_NAME
            and str(persisted_ticket["status"]) in {"approved", "closed"}
        ):
            # PRD09 入流与外采 pending posting 都只在审批结论落库后触发。
            create_approved_approval_prd09_intake(
                connection,
                company_id=auth_context.company_id,
                ticket_id=ticket_id,
                initiator_id=auth_context.actor_id,
                source_channel=_source_channel_from_auth(auth_context),
            )
            external_purchase.create_external_service_purchase_pending_posting(connection=connection, company_id=auth_context.company_id, ticket_row=persisted_ticket, workflow_context=workflow_context or {}, actor_id=auth_context.actor_id)  # noqa: E501
        final_ticket_payload = approval_ticket_row_to_payload(persisted_ticket)
        if workflow_context is not None:
            final_ticket_payload.update(workflow_context)
        node_notification_plans = build_approval_node_email_notifications(
            connection=connection,
            company_id=auth_context.company_id,
            ticket=final_ticket_payload,
            state_transition=state_transition_payload,
            handled_by=auth_context.actor_id,
        )

    notification_plans = [
        *_to_notification_plans(payload.get("notifications")),
        *node_notification_plans,
    ]
    dispatch_approval_email_notifications(
        company_id=auth_context.company_id,
        ticket_id=ticket_id,
        notifications=notification_plans,
    )
    if _nullable_str(final_ticket_payload.get("source_channel")) == "team_bot":
        # 中文注释：
        # PRD 要求 Teams 来源审批单在补件/驳回/通过等正式状态变化后也要实时刷新。
        # 这里把 ticket 级 Teams 回刷放在事务提交与邮件发送之后执行，确保申请人看
        # 到的 Adaptive Card 始终基于已落库的 canonical 审批状态，而不是中间态。
        refresh_team_bot_approval_card_for_ticket(
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )

    log_backend_task_lifecycle_events(
        logger=logger,
        message_template="approval_telemetry %s",
        module=APPROVAL_MODULE_NAME,
        company_id=auth_context.company_id,
        role=normalize_backend_task_role(auth_context.role.value),
        channel=auth_context.channel.value,
        tool_name=tool_name,
        business_ref_type="approval_ticket",
        business_ref_id=ticket_id,
        job_type="approval",
    )

    return ApprovalWorkflowResponseContract(
        message=message,
        result_status=result_status,
        ticket=_to_approval_ticket_contract(final_ticket_payload),
        state_transition=_to_state_transition_contract(state_transition_payload),
        action_log=_to_action_log_contract(action_log_row) if action_log_row is not None else None,
        rule_hits=[_to_rule_hit_contract(row) for row in rule_hit_rows],
        notifications=notification_plans,
    )


def _load_ticket_with_context(*, company_id: str, ticket_id: str) -> dict[str, object]:
    """读取审批单并补齐最近一次工作流上下文快照。
    Args:
        company_id: 公司 ID。
        ticket_id: 审批单 ID。
    Returns:
        dict[str, object]: 包含主表字段 + 上下文快照字段的 ticket。
    """
    with get_engine().begin() as connection:
        row = get_approval_ticket_row(
            connection,
            company_id=company_id,
            ticket_id=ticket_id,
        )
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="approval ticket not found",
            )
        ticket = approval_ticket_row_to_payload(row)
        ticket["applicant_id"] = (
            canonical_company_actor_id(
                connection,
                company_id=company_id,
                actor_id=ticket.get("applicant_id"),
            )
            or _nullable_str(ticket.get("applicant_id"))
        )
        workflow_context = get_latest_workflow_context_snapshot(
            connection,
            company_id=company_id,
            ticket_id=ticket_id,
        )
        if workflow_context is not None:
            ticket.update(workflow_context)
        return ticket


def _canonicalize_action_log_actors(
    *,
    connection: Connection,
    company_id: str,
    action_logs: Sequence[RowMapping | Mapping[str, object]],
) -> list[RowMapping | Mapping[str, object]]:
    """把审批动作日志里的 approver_id 归一到 canonical user_id。

    中文说明：
    数据库存档继续保留原始 actor 以满足审计追溯，但详情接口返回和回看权限判断
    应该面向“公司成员”而不是某一端的临时 actor id。这里按公司 binding 归一化，
    既保证历史 Teams 审批人能在 Desktop 回看，也让前端时间线拿到稳定用户标签。
    """

    normalized_logs: list[RowMapping | Mapping[str, object]] = []
    for row in action_logs:
        canonical_approver_id = canonical_company_actor_id(
            connection,
            company_id=company_id,
            actor_id=row.get("approver_id"),
        )
        if canonical_approver_id is None:
            normalized_logs.append(row)
            continue
        mutable_row = {str(key): value for key, value in row.items()}
        mutable_row["approver_id"] = canonical_approver_id
        normalized_logs.append(mutable_row)
    return normalized_logs


def _ticket_version(ticket: Mapping[str, object]) -> int:
    """读取并归一化审批材料版本号。
    Args:
        ticket: 当前审批单快照。
    Returns:
        int: 可用于并发校验的正整数版本号，异常输入统一回退到 1。
    """
    raw_value = ticket.get("ticket_version")
    if isinstance(raw_value, bool):
        return 1
    if isinstance(raw_value, int):
        return raw_value if raw_value >= 1 else 1
    if isinstance(raw_value, float):
        parsed = int(raw_value)
        return parsed if parsed >= 1 else 1
    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        if not stripped:
            return 1
        try:
            parsed = int(float(stripped))
            return parsed if parsed >= 1 else 1
        except ValueError:
            return 1
    return 1


def _next_ticket_version(ticket: Mapping[str, object]) -> int:
    """计算下一次补件后的材料版本号。"""
    return _ticket_version(ticket) + 1


def _build_material_change_summary(*, request: ApprovalSupplementRequestContract) -> str:
    """构建前端提醒可直接展示的最小变更摘要。"""
    supplement_items = [item.strip() for item in request.supplement_items if item.strip()]
    joined_items = ", ".join(supplement_items) if supplement_items else "supplement_items"
    evidence_count = len(request.evidence_source_file_ids or [])
    edited_fields = []
    if request.amount_minor is not None:
        edited_fields.append("amount")
    if "purpose_description" in request.model_fields_set:
        edited_fields.append("purpose")
    edit_suffix = f"; edited={', '.join(edited_fields)}" if edited_fields else ""
    if evidence_count > 0:
        return f"supplemented: {joined_items}; evidence_files={evidence_count}{edit_suffix}"
    return f"supplemented: {joined_items}{edit_suffix}"


def _publish_material_updated_event(
    *,
    auth_context: AuthContext,
    ticket_id: str,
    ticket_version: int,
    updated_at: str,
    change_summary: str,
) -> None:
    """补件落库后广播材料更新事件。"""
    approval_realtime_hub.publish_material_updated(
        company_id=auth_context.company_id,
        ticket_id=ticket_id,
        ticket_version=ticket_version,
        updated_by=auth_context.actor_id,
        updated_at=updated_at,
        change_summary=change_summary,
    )


def _assert_ticket_version_matches(
    *,
    ticket: Mapping[str, object],
    auth_context: AuthContext,
    submitted_ticket_version: int | None,
    action: str,
) -> None:
    # Desktop 审批页面必须带 ticket_version 做并发校验；Teams/系统通道暂不强制。
    if auth_context.channel is Channel.DESKTOP and submitted_ticket_version is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="ticket_version is required for approval action on desktop channel",
        )
    if submitted_ticket_version is None:
        return
    current_ticket_version = _ticket_version(ticket)
    if submitted_ticket_version == current_ticket_version:
        return
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "reason_code": TICKET_VERSION_CONFLICT_REASON_CODE,
            "message": (
                "approval material has been updated, please reload and review latest materials"
            ),
            "action": action,
            "ticket_id": _nullable_str(ticket.get("ticket_id")),
            "submitted_ticket_version": submitted_ticket_version,
            "current_ticket_version": current_ticket_version,
        },
    )


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _source_channel_from_auth(auth_context: AuthContext) -> SourceChannel:
    """把审批动作 channel 转成下游任务 source_channel。"""
    try:
        return SourceChannel(auth_context.channel.value)
    except ValueError:
        return SourceChannel.DESKTOP


def _assert_can_view(
    *,
    ticket: Mapping[str, object],
    auth_context: AuthContext,
    action_logs: Sequence[RowMapping | Mapping[str, object]] | None = None,
) -> None:
    """校验当前用户是否可查看审批单。
    Args:
        ticket: 审批单快照。
        auth_context: 当前鉴权上下文。
        action_logs: 当前审批单已有动作日志；存在时可放宽给历史审批人回看详情。
    """
    if auth_context.role is AppRole.SYSTEM:
        return
    if (
        auth_context.role is AppRole.FINANCE
        and _nullable_str(ticket.get("current_node")) == "finance_review"
    ):
        return
    if (
        auth_context.role is AppRole.DEPARTMENT_HEAD
        and _nullable_str(ticket.get("current_node")) == "department_review"
    ):
        return
    if (
        auth_context.role is AppRole.OWNER
        and _nullable_str(ticket.get("current_node")) == "owner_review"
    ):
        return
    applicant_id = _nullable_str(ticket.get("applicant_id"))
    if matches_auth_actor(auth_context, applicant_id):
        return
    # 审批详情与列表保持同一行级可见性：后续节点审批人只有等 current_node
    # 流转到自己后才可查看；已经处理过的审批人保留只读回看权限。
    if action_logs and matches_any_auth_actor(
        auth_context,
        (_nullable_str(log.get("approver_id")) for log in action_logs),
    ):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="approval ticket is not visible to current actor",
    )


def _assert_can_supplement(*, ticket: Mapping[str, object], auth_context: AuthContext) -> None:
    """校验当前用户是否可补件。
    Args:
        ticket: 审批单快照。
        auth_context: 当前鉴权上下文。
    """
    applicant_id = _nullable_str(ticket.get("applicant_id"))
    if not matches_auth_actor(auth_context, applicant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="only applicant can supplement approval ticket",
        )
    ticket_status = _nullable_str(ticket.get("status")) or ""
    current_node = _nullable_str(ticket.get("current_node")) or ""
    _assert_status_current_node_consistent(ticket_status=ticket_status, current_node=current_node)
    if ticket_status == "pending_owner":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="supplement is not allowed after finance approval (pending_owner)",
        )
    if ticket_status in {"approved", "closed"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="supplement is not allowed after finance approval or ticket closure",
        )
    active_approval_statuses = {"pending_department_head", "pending_finance"}
    if ticket_status not in {"pending_supplemental", *active_approval_statuses}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "supplement is only allowed on pending_supplemental, "
                "pending_department_head, or pending_finance"
            ),
        )
    if ticket_status in active_approval_statuses and current_node not in {
        "department_review",
        "finance_review",
    }:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="supplement is only allowed before finance approval",
        )


def _assert_can_decide(
    *,
    ticket: Mapping[str, object],
    auth_context: AuthContext,
    action: str,
) -> None:
    """校验审批决策动作（通过/驳回/退回补件）是否允许。
    Args:
        ticket: 审批单快照。
        auth_context: 当前鉴权上下文。
        action: 动作编码，用于错误信息。
    """
    # 审批动作要同时看“角色 + 当前节点”，仅靠动作权限不足以避免跨节点误操作。
    current_node = _nullable_str(ticket.get("current_node")) or ""
    ticket_status = _nullable_str(ticket.get("status")) or ""
    _assert_status_current_node_consistent(ticket_status=ticket_status, current_node=current_node)
    if current_node == "department_review":
        # 中文注释：员工报销现在必须先经过部门负责人节点。
        # 这里显式把 department_review 与 finance_review 拆开，避免 finance
        # 角色继续越过部门责任人直接处理首个审批节点。
        if auth_context.role is not AppRole.DEPARTMENT_HEAD:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=_build_approval_decision_role_denied_detail(
                    action=action,
                    current_role=auth_context.role,
                    required_role=AppRole.DEPARTMENT_HEAD,
                    current_node="department_review",
                ),
            )
        return
    if current_node == "owner_review":
        # PRD11 的老板/Owner 节点只有 approve/reject 两条出边；补件只能由财务节点发起，
        # 否则 Teams/Web 会在 owner_review 上产生一条 PRD 未定义的状态迁移。
        if action == "approval.return":
            raise HTTPException(
                # 中文注释：这里不是“当前人没有权限看/点这个接口”，而是当前审批
                # 已经推进到 owner_review，工作流语义上不允许再回到补件分支。对外
                # 必须收口成 409 conflict，提醒调用方该动作只允许发生在老板节点之前。
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "return for supplement is only available before owner_review "
                    "(department_head or finance node)"
                ),
            )
        if auth_context.role is not AppRole.OWNER:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=_build_approval_decision_role_denied_detail(
                    action=action,
                    current_role=auth_context.role,
                    required_role=AppRole.OWNER,
                    current_node="owner_review",
                ),
            )
        return
    if auth_context.role is not AppRole.FINANCE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_build_approval_decision_role_denied_detail(
                action=action,
                current_role=auth_context.role,
                required_role=AppRole.FINANCE,
                current_node=current_node or "finance_review",
            ),
        )


def _assert_status_current_node_consistent(*, ticket_status: str, current_node: str) -> None:
    """校验审批状态和当前节点是否是一组合法组合。"""
    expected_node_by_status = {
        "pending_supplemental": "applicant_supplement",
        "pending_department_head": "department_review",
        "pending_finance": "finance_review",
        "pending_owner": "owner_review",
    }
    expected_node = expected_node_by_status.get(ticket_status)
    if expected_node is None or current_node == expected_node:
        return
    # 新建审批单必须保证状态和节点同步；这里直接报 409，避免继续进入角色判断后
    # 给用户返回“某角色无权限”的误导性错误。
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "reason_code": "approval_status_current_node_mismatch",
            "message": "approval status and current_node are inconsistent",
            "status": ticket_status,
            "current_node": current_node,
            "expected_current_node": expected_node,
        },
    )


def _build_approval_decision_role_denied_detail(
    *,
    action: str,
    current_role: AppRole,
    required_role: AppRole,
    current_node: str,
) -> dict[str, object]:
    # 权限拒绝统一返回结构化 detail，前端可以直接展示“当前角色/需要角色”。
    # 这比只返回一段字符串更稳定：页面可按字段渲染，不需要依赖 brittle 的文案解析。
    message = (
        f"当前角色 {current_role.value} 无法执行 {action}，"
        f"节点 {current_node} 需要 {required_role.value} 角色。"
    )
    return {
        "reason_code": "approval_decision_role_required",
        "message": message,
        "action": action,
        "current_role": current_role.value,
        "required_role": required_role.value,
        "required_roles": [required_role.value],
        "current_node": current_node,
    }


def _assert_verifier_allows_approval_decision(
    *,
    auth_context: AuthContext,
    ticket_id: str,
    operation: str,
) -> None:
    # 中文注释：审批通过/驳回/退回会持久化 ticket 和 action log，必须在
    # skill dispatch 与 DB 写入之前同步消费 verifier gate。
    verifier_gate = evaluate_sync_verifier_gate(
        module_hint="approval",
        operation=operation,
        prompt_id="approval.owner_team_bot_decision",
        reason_codes=("approval_decision_verifier_gate",),
        runtime_context={
            "company_id": auth_context.company_id,
            "ticket_id": ticket_id,
            "actor_id": auth_context.actor_id,
        },
    )
    if verifier_gate.allow_write:
        return
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "reason_code": "approval_verifier_blocked",
            "verifier_verdict": verifier_gate.verification_status.value,
            "verifier_reason_codes": list(verifier_gate.reason_codes),
            "human_review_required": verifier_gate.human_review_required,
            "degraded": verifier_gate.degraded,
            "provider_error_code": verifier_gate.provider_error_code,
        },
    )


def _assert_can_close(*, ticket: Mapping[str, object], auth_context: AuthContext) -> None:
    """校验归档动作是否允许。"""
    ticket_status = _nullable_str(ticket.get("status")) or ""
    if (
        ticket_status == "pending_supplemental"
        and _nullable_str(ticket.get("current_node")) == "applicant_supplement"
    ):
        if matches_auth_actor(auth_context, _nullable_str(ticket.get("applicant_id"))):
            return
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="only applicant can close a returned approval ticket",
        )
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="manual close is only allowed for returned applicant tickets",
    )


def _build_skill_context(auth_context: AuthContext, locale: str | None = None) -> SkillContext:
    """把 API 鉴权上下文转换为 Skill 运行上下文。
    Args:
        auth_context: 当前鉴权上下文。
        locale: 可选语言标识，未传时默认 en-US。
    Returns:
        SkillContext: Skill 运行时需要的上下文对象。
    """
    return SkillContext(
        company_id=auth_context.company_id,
        role=auth_context.role.value,
        channel=auth_context.channel.value,
        locale=locale or "en-US",
        metadata={
            "actor_id": auth_context.actor_id,
            "user_id": auth_context.user_id or auth_context.actor_id,
        },
    )
