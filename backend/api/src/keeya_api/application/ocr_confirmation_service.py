"""OCR 确认、作废和员工 Teams 动作服务。

AI 拆分将 finance 确认、mark_invalid 和 employee Teams 轻量动作集中到这里。
这些路径仍通过 store 层 guard/resolve 消费 action token，不新增任何旁路写 confirmed_value 的入口。
"""

from __future__ import annotations

from dataclasses import dataclass

from keeya_api.application.ocr_prompt_dispatch_service import (
    CONFIRM_FIELDS_TOOL,
    _dispatch_ocr_tool,
    _log_mark_invalid_task_correlation,
    _log_mark_invalid_telemetry,
    _log_ocr_prompt_completed,
    _log_ocr_prompt_reference,
    _log_ocr_task_correlation,
    _log_ocr_telemetry,
    _resolve_ocr_prompt_reference,
)
from keeya_api.application.ocr_runtime import (
    OCR_CONFIRM_OPERATION,
    InvalidOcrRuntimeContextError,
    build_ocr_runtime_context,
)
from keeya_api.application.ocr_submission_service import (
    _payload_mapping,
    _response_context_from_summary,
    _summary_response_from_summary,
)
from keeya_api.application.ocr_task_envelope import build_ocr_task_envelope
from keeya_api.infra.ocr_prompt_reference import build_ocr_prompt_runtime
from keeya_api.infra.ocr_task_store import (
    get_ocr_task_summary,
    guard_confirm_fields_action,
    guard_mark_invalid_action,
    resolve_confirm_fields,
    resolve_employee_team_action,
    resolve_mark_invalid,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    OcrConfirmParsedFieldsRequestContract,
    OcrConfirmParsedFieldsResponseContract,
    OcrEmployeeTeamActionRequestContract,
    OcrTaskSummaryResponseContract,
)
from keeya_domain import AppRole, Channel


@dataclass(frozen=True, slots=True)
class OcrMarkInvalidRequest:
    source_file_id: str
    job_id: str
    job_version: int
    message_version: int
    action_token: str
    action_expires_at: str
    actor_id: str
    role: str
    channel: str
    invalid_reason: str | None = None
    locale: str | None = None
    company_id: str | None = None


def submit_confirm_parsed_fields(
    request: OcrConfirmParsedFieldsRequestContract,
    auth_context: AuthContext,
) -> OcrConfirmParsedFieldsResponseContract:
    runtime_context = build_ocr_runtime_context(
        actor_id=auth_context.actor_id,
        role=auth_context.role,
        channel=auth_context.channel,
        source_channel=None,
        locale=request.locale,
        company_id=auth_context.company_id,
        operation=OCR_CONFIRM_OPERATION,
    )
    guard_result = guard_confirm_fields_action(
        company_id=runtime_context.company_id,
        source_file_id=request.source_file_id,
        actor_id=auth_context.actor_id,
        job_id=request.job_id,
        job_version=request.job_version,
        message_version=request.message_version,
        action_token=request.action_token,
        action_expires_at=request.action_expires_at,
    )
    if guard_result.disposition == "idempotent_latest_state":
        summary = guard_result.summary
        assert summary is not None
        response_context = _response_context_from_summary(runtime_context, summary)
        return OcrConfirmParsedFieldsResponseContract(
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
            task_state=response_context.task_state,
            verification_status=response_context.verification_status,
            message="parsed fields confirmation already applied",
            context_summary=response_context,
        )

    pending_action = guard_result.pending_action
    assert pending_action is not None
    assert pending_action.action_token is not None
    assert pending_action.action_expires_at is not None

    task_envelope = build_ocr_task_envelope(
        business_ref_id=request.source_file_id,
        source_channel=pending_action.source_channel,
        operation=OCR_CONFIRM_OPERATION,
        job_id=pending_action.job_id,
        created_at=pending_action.created_at,
    )
    prompt_reference = _resolve_ocr_prompt_reference(
        CONFIRM_FIELDS_TOOL,
        role=runtime_context.role,
        channel=runtime_context.channel.value,
    )
    prompt_runtime = build_ocr_prompt_runtime(
        prompt_reference=prompt_reference,
        runtime_context=runtime_context,
    )
    tool_arguments: dict[str, object] = {
        "source_file_id": request.source_file_id,
        "confirmed_fields": request.confirmed_fields,
        "job_id": pending_action.job_id,
    }
    if request.override_reason is not None:
        tool_arguments["override_reason"] = request.override_reason

    skill_result, prompt_observation = _dispatch_ocr_tool(
        tool_name=CONFIRM_FIELDS_TOOL,
        prompt_runtime=prompt_runtime,
        task_envelope=task_envelope,
        runtime_context=runtime_context,
        role=runtime_context.role,
        channel=runtime_context.channel.value,
        source_file_id=request.source_file_id,
        arguments=tool_arguments,
        extra_metadata={
            "confirmed_fields": request.confirmed_fields,
            "action_token": request.action_token,
            "message_version": request.message_version,
            "job_version": request.job_version,
        },
    )
    resolution = resolve_confirm_fields(
        company_id=runtime_context.company_id,
        source_file_id=request.source_file_id,
        job_id=request.job_id,
        job_version=request.job_version,
        action_token=request.action_token,
        actor_id=auth_context.actor_id,
        confirmed_fields=request.confirmed_fields,
        persisted_confirmed_fields=(
            _payload_mapping(skill_result.payload, "confirmed_values")
            or request.confirmed_fields
        ),
        override_reason=request.override_reason,
    )
    summary = get_ocr_task_summary(
        company_id=runtime_context.company_id,
        job_id=resolution.job_id,
    )

    response_context = _response_context_from_summary(runtime_context, summary)
    response = OcrConfirmParsedFieldsResponseContract(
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
        task_state=response_context.task_state,
        verification_status=response_context.verification_status,
        message=str(
            skill_result.payload.get("message", "parsed fields confirmation accepted")
        ),
        context_summary=response_context,
    )
    _log_ocr_prompt_completed(
        runtime_context=response_context,
        task_envelope=task_envelope,
        role=runtime_context.role,
        channel=runtime_context.channel.value,
        tool_name=CONFIRM_FIELDS_TOOL,
        prompt_runtime=prompt_runtime,
        prompt_observation=prompt_observation,
    )
    _log_ocr_telemetry(
        runtime_context=response_context,
        task_envelope=task_envelope,
        role=runtime_context.role,
        channel=runtime_context.channel.value,
        tool_name=CONFIRM_FIELDS_TOOL,
        prompt_runtime=prompt_runtime,
        prompt_observation=prompt_observation,
    )
    _log_ocr_task_correlation(
        runtime_context=response_context,
        task_envelope=task_envelope,
        role=runtime_context.role,
        channel=runtime_context.channel.value,
        tool_name=CONFIRM_FIELDS_TOOL,
    )
    _log_ocr_prompt_reference(
        role=runtime_context.role,
        channel=runtime_context.channel.value,
        tool_name=CONFIRM_FIELDS_TOOL,
        task_envelope=task_envelope,
        prompt_reference=prompt_reference,
    )
    return response


def submit_mark_invalid(
    request: OcrMarkInvalidRequest,
    auth_context: AuthContext,
) -> OcrConfirmParsedFieldsResponseContract:
    # `mark_invalid` 的权限比通用 OCR runtime 更严格：
    # runtime 会把 owner 归一成 finance 以复用 OCR 查看/确认语义，
    # 但本动作在 PRD 中被定义为“只有 finance + desktop 可执行”。
    # 因此这里必须先基于原始 auth role 做硬门禁，避免 owner 借归一化逻辑成功作废凭证。
    if auth_context.role is not AppRole.FINANCE:
        raise InvalidOcrRuntimeContextError(
            "mark_invalid currently only supports finance role"
        )
    runtime_context = build_ocr_runtime_context(
        actor_id=auth_context.actor_id,
        role=auth_context.role,
        channel=auth_context.channel,
        source_channel=None,
        locale=request.locale,
        company_id=auth_context.company_id,
        operation=OCR_CONFIRM_OPERATION,
    )
    guard_result = guard_mark_invalid_action(
        company_id=runtime_context.company_id,
        source_file_id=request.source_file_id,
        actor_id=auth_context.actor_id,
        job_id=request.job_id,
        job_version=request.job_version,
        message_version=request.message_version,
        action_token=request.action_token,
        action_expires_at=request.action_expires_at,
    )
    if guard_result.disposition == "idempotent_latest_state":
        summary = guard_result.summary
        assert summary is not None
        response_context = _response_context_from_summary(runtime_context, summary)
        return OcrConfirmParsedFieldsResponseContract(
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
            task_state=response_context.task_state,
            verification_status=response_context.verification_status,
            message="invoice file already marked invalid",
            context_summary=response_context,
        )

    pending_action = guard_result.pending_action
    assert pending_action is not None

    resolution = resolve_mark_invalid(
        company_id=runtime_context.company_id,
        source_file_id=request.source_file_id,
        job_id=request.job_id,
        job_version=request.job_version,
        action_token=request.action_token,
        actor_id=auth_context.actor_id,
        invalid_reason=request.invalid_reason,
    )
    summary = get_ocr_task_summary(
        company_id=runtime_context.company_id,
        job_id=resolution.job_id,
    )
    response_context = _response_context_from_summary(runtime_context, summary)
    response = OcrConfirmParsedFieldsResponseContract(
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
        task_state=response_context.task_state,
        verification_status=response_context.verification_status,
        message="invoice file marked invalid",
        context_summary=response_context,
    )
    # `mark_invalid` 是确定性后端动作，不再经过 prompt/tool 调度。
    # 这里单独补 telemetry/correlation，确保动作收口后的
    # task_state / verification_status / confirmation_status 仍和 parse/confirm
    # 链路使用同一口径，避免 reviewer 只能从数据库侧拼状态。
    _log_mark_invalid_telemetry(
        runtime_context=response_context,
        pending_action=pending_action,
        invalid_reason=request.invalid_reason,
    )
    _log_mark_invalid_task_correlation(
        runtime_context=response_context,
        pending_action=pending_action,
    )
    return response


def submit_employee_team_action(
    request: OcrEmployeeTeamActionRequestContract,
    auth_context: AuthContext,
) -> OcrTaskSummaryResponseContract:
    if auth_context.role not in {AppRole.EMPLOYEE, AppRole.DEPARTMENT_HEAD}:
        raise InvalidOcrRuntimeContextError(
            "employee Teams OCR action currently only supports employee-compatible role"
        )
    if auth_context.channel is not Channel.TEAM_BOT:
        raise InvalidOcrRuntimeContextError(
            "employee Teams OCR action currently only supports team_bot channel"
        )
    # 员工 Teams 动作只是轻量判断，不进入 confirm prompt/tool，
    # 更不能写 `confirmed_fields_json` 或触发 PRD09。所有状态变更交给 store
    # 的 action-token + CAS 闭环完成，确保 late action 不会覆盖新版本任务。
    summary = resolve_employee_team_action(
        company_id=auth_context.company_id,
        source_file_id=request.source_file_id,
        job_id=request.job_id,
        job_item_id=request.job_item_id,
        job_version=request.job_version,
        message_version=request.message_version,
        object_version=request.object_version,
        action_type=request.action_type,
        action_token=request.action_token,
        action_expires_at=request.action_expires_at,
        actor_id=auth_context.actor_id,
        actor_user_id=auth_context.user_id,
        employee_decision=request.employee_decision,
        feedback_note=request.feedback_note,
        replacement_source_file_id=request.replacement_source_file_id,
        resume_target=request.resume_target,
    )
    return _summary_response_from_summary(summary, auth_context=auth_context)
