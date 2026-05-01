"""OCR submit 与任务摘要响应服务。

本模块承接发票 OCR 提交、任务读取和 action token 响应脱敏。它只读取持久化
OCR task summary，不在前端请求或聊天内容中推导业务可信状态。
"""

from __future__ import annotations

from collections.abc import Mapping

from keeya_api.application.ocr_runtime import OCR_PARSE_OPERATION, build_ocr_runtime_context
from keeya_api.infra.ocr_task_store import (
    OcrTaskSummary,
    create_ocr_submission,
    get_ocr_task_summary,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    OcrEmployeeResolutionPayloadContract,
    OcrParseInvoiceRequestContract,
    OcrRuntimeContextContract,
    OcrTaskAcceptedResponseContract,
    OcrTaskSummaryResponseContract,
)
from keeya_domain import AppRole, Channel, TaskState

OCR_JOB_TYPE = "invoice_ocr"


def submit_invoice_ocr(
    request: OcrParseInvoiceRequestContract,
    auth_context: AuthContext,
) -> OcrTaskAcceptedResponseContract:
    runtime_context = build_ocr_runtime_context(
        actor_id=auth_context.actor_id,
        role=auth_context.role,
        channel=auth_context.channel,
        source_channel=request.source_channel,
        locale=request.locale,
        company_id=auth_context.company_id,
        operation=OCR_PARSE_OPERATION,
    )
    submission = create_ocr_submission(
        company_id=runtime_context.company_id,
        source_file_id=request.source_file_id,
        source_channel=runtime_context.source_channel,
        initiator_id=auth_context.actor_id,
        source_file_owner_id=auth_context.user_id or auth_context.actor_id,
    )
    summary = get_ocr_task_summary(
        company_id=runtime_context.company_id,
        job_id=submission.job_id,
    )
    response_context = _response_context_from_summary(runtime_context, summary)
    return OcrTaskAcceptedResponseContract(
        accepted=True,
        status="accepted",
        job_id=summary.job_id,
        job_type=summary.job_type,
        required_action_type=summary.required_action_type,
        business_ref_type=summary.business_ref_type,
        business_ref_id=summary.business_ref_id,
        job_version=summary.job_version,
        message_version=summary.message_version,
        action_token=summary.action_token,
        action_expires_at=summary.action_expires_at,
        task_state=summary.task_state,
        verification_status=summary.verification_status,
        message=(
            "invoice OCR task accepted"
            if summary.task_state is TaskState.QUEUED
            else f"invoice OCR task state: {summary.task_state.value}"
        ),
        context_summary=response_context,
    )


def get_ocr_task(*, auth_context: AuthContext, job_id: str) -> OcrTaskSummaryResponseContract:
    summary = get_ocr_task_summary(company_id=auth_context.company_id, job_id=job_id)
    return _summary_response_from_summary(summary, auth_context=auth_context)


def _summary_response_from_summary(
    summary: OcrTaskSummary,
    *,
    auth_context: AuthContext | None = None,
) -> OcrTaskSummaryResponseContract:
    employee_resolution_payload = (
        OcrEmployeeResolutionPayloadContract(**summary.employee_resolution_payload)
        if summary.employee_resolution_payload is not None
        else None
    )
    action_token = summary.action_token
    action_expires_at = summary.action_expires_at
    object_version = summary.object_version
    if auth_context is not None and not _can_view_current_action_token(
        summary,
        auth_context=auth_context,
    ):
        # OCR summary 会同时服务 finance desktop 和 Teams 卡片。
        # 员工完成轻量动作后，当前 action 已切到 finance；这里按当前
        # required_actor_role 做最后一道响应脱敏，避免把 finance token 回传给员工。
        action_token = None
        action_expires_at = None
        object_version = None
    return OcrTaskSummaryResponseContract(
        job_id=summary.job_id,
        job_type=summary.job_type,
        task_state=summary.task_state,
        verification_status=summary.verification_status,
        required_action_type=summary.required_action_type,
        business_ref_type=summary.business_ref_type,
        business_ref_id=summary.business_ref_id,
        job_version=summary.job_version,
        message_version=summary.message_version,
        action_token=action_token,
        action_expires_at=action_expires_at,
        current_job_item_id=summary.current_job_item_id,
        object_version=object_version,
        required_actor_role=summary.required_actor_role,
        is_expired=summary.is_expired,
        is_superseded=summary.is_superseded,
        is_stale=summary.is_stale,
        stale_reason=summary.stale_reason,
        expired_reason=summary.expired_reason,
        superseded_by_job_id=summary.superseded_by_job_id,
        employee_resolution_payload=employee_resolution_payload,
    )


def _can_view_current_action_token(
    summary: OcrTaskSummary,
    *,
    auth_context: AuthContext,
) -> bool:
    if summary.action_token is None:
        return True
    if summary.task_state is not TaskState.REQUIRES_USER_ACTION:
        return False
    if summary.required_actor_role == "employee":
        return (
            auth_context.role in {AppRole.EMPLOYEE, AppRole.DEPARTMENT_HEAD}
            and auth_context.channel is Channel.TEAM_BOT
        )
    if summary.required_actor_role == "finance":
        return auth_context.role in {AppRole.FINANCE, AppRole.OWNER}
    return False


def _payload_mapping(
    payload: Mapping[str, object],
    key: str,
) -> dict[str, object] | None:
    value = payload.get(key)
    if isinstance(value, Mapping):
        return {str(field): field_value for field, field_value in value.items()}
    return None


def _response_context_from_summary(
    runtime_context: OcrRuntimeContextContract,
    summary: OcrTaskSummary,
) -> OcrRuntimeContextContract:
    return runtime_context.model_copy(
        update={
            "task_state": summary.task_state,
            "verification_status": summary.verification_status,
            "requires_user_action_type": summary.required_action_type,
        }
    )
