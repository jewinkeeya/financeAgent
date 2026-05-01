from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel

from keeya_api.application.batch_ocr import (
    BatchOcrApplicationError,
    get_batch_ocr,
    submit_batch_ocr,
)
from keeya_api.application.ocr import (
    OcrMarkInvalidRequest,
    get_ocr_task,
    submit_confirm_parsed_fields,
    submit_employee_team_action,
    submit_invoice_ocr,
    submit_mark_invalid,
)
from keeya_api.application.ocr_runtime import InvalidOcrRuntimeContextError
from keeya_api.application.task_action_token_validator import (
    is_action_lifecycle_reason,
    public_action_lifecycle_reason,
)
from keeya_api.auth import auth_guard
from keeya_api.auth.dependencies import (
    AUTH_CONTEXT_DEPENDENCY,
    authorize_secondary_access,
    resolve_ocr_job_policy_target,
)
from keeya_api.infra.ocr_prompt_reference import OcrPromptReferenceError
from keeya_api.infra.ocr_task_store import (
    ConfirmFieldsActionConflictError,
    ConfirmFieldsActionNotFoundError,
    OcrChecksumDuplicateConflictError,
    OcrTaskNotFoundError,
    RequiredActionConflictError,
    RequiredActionNotFoundError,
    SourceFileNotFoundError,
)
from keeya_api.memory.short_term_runtime import safe_record_action_memory_context
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    OcrConfirmParsedFieldsRequestContract,
    OcrConfirmParsedFieldsResponseContract,
    OcrEmployeeTeamActionRequestContract,
    OcrParseInvoiceRequestContract,
    OcrTaskAcceptedResponseContract,
    OcrTaskSummaryResponseContract,
)
from keeya_domain import AppRole, Channel, LlmViewScope, MaskingPolicy

router = APIRouter(prefix="/ocr", tags=["ocr"])
PARSE_INVOICE_AUTH = Depends(
    auth_guard(
        required_actions=("expense.submit", "ocr.confirm"),
        allowed_llm_scopes=(LlmViewScope.SUMMARY_ONLY, LlmViewScope.AUTHORIZED_DETAIL),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)
CONFIRM_FIELDS_AUTH = Depends(
    auth_guard(
        required_actions=("ocr.confirm",),
        allowed_llm_scopes=(LlmViewScope.AUTHORIZED_DETAIL,),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)
GET_TASK_AUTH = AUTH_CONTEXT_DEPENDENCY
EMPLOYEE_TEAM_ACTION_AUTH = Depends(
    auth_guard(
        required_actions=("task.view_self", "expense.submit", "expense.supplement"),
        allowed_llm_scopes=(LlmViewScope.SUMMARY_ONLY,),
        allowed_masking_policies=(MaskingPolicy.PARTIAL_MASK,),
        share_mode="deny",
    )
)


class OcrMarkInvalidRequestModel(BaseModel):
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


class BatchOcrSubmitRequestModel(BaseModel):
    # /ocr/batch 的 body 只暴露批量输入和可选幂等 key；
    # 身份、角色、租户和 channel 一律来自 AuthContext，避免客户端伪造批量可见范围。
    file_ids: list[str]
    source_batch_id: str | None = None
    locale: str | None = None


class BatchOcrItemModel(BaseModel):
    file_id: str
    job_id: str | None = None
    status: Literal["processing", "confirmed", "requires_user_action", "failed"]
    next_action: str | None = None
    error_code: str | None = None
    failure_reason: str | None = None


class BatchOcrDesktopSummaryModel(BaseModel):
    view: Literal["desktop_full"]
    batch_id: str
    source_batch_id: str
    batch_hash: str
    status: Literal["processing", "completed"]
    total_files: int
    auto_confirmed_count: int
    requires_user_action_count: int
    failed_count: int
    processing_count: int
    items: list[BatchOcrItemModel]


class BatchOcrPersonalActionModel(BaseModel):
    file_id: str
    job_id: str | None = None
    next_action: str | None = None
    error_code: str | None = None


class BatchOcrTeamBotCompactModel(BaseModel):
    view: Literal["team_bot_compact"]
    status: Literal["processing", "completed"]
    total_files: int
    summary_messages: list[str]
    personal_actions: list[BatchOcrPersonalActionModel]


def _assert_ocr_request_auth_match(
    *,
    actor_id: str,
    role: str,
    channel: str,
    company_id: str | None,
    auth_context: AuthContext,
) -> None:
    if actor_id != auth_context.actor_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request actor_id does not match auth context",
        )
    if role != auth_context.role.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request role does not match auth context",
        )
    if channel != auth_context.channel.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request channel does not match auth context",
        )
    if company_id is not None and company_id != auth_context.company_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request company_id does not match auth context",
        )


def _build_required_action_conflict_detail(
    exc: RequiredActionConflictError,
) -> dict[str, object]:
    public_reason_code = public_action_lifecycle_reason(exc.reason_code)
    detail: dict[str, object] = {
        "message": str(exc),
        "reason_code": (
            public_reason_code
            if is_action_lifecycle_reason(exc.reason_code)
            else exc.reason_code
        ),
        "job_id": exc.job_id,
    }
    if is_action_lifecycle_reason(exc.reason_code):
        # 中文说明：对外 reason_code 固定为产品可识别的生命周期错误，
        # 内部 reason 仅作为安全调试提示，不包含 raw action_token 或用户输入明细。
        detail["internal_reason_code"] = exc.reason_code
        # 中文说明：短期记忆仍需要稳定区分 message/object 版本冲突等 stale 原因，
        # 但不能把一次性凭证或用户提交明细写入 memory payload。
        detail["stale_reason"] = exc.reason_code
    if exc.job_version is not None:
        detail["job_version"] = exc.job_version
    if exc.message_version is not None:
        detail["message_version"] = exc.message_version
    return detail


def _status_for_required_action_conflict(exc: RequiredActionConflictError) -> int:
    """将 action token 生命周期错误映射为 HTTP 410。"""

    if is_action_lifecycle_reason(exc.reason_code):
        return status.HTTP_410_GONE
    return status.HTTP_409_CONFLICT


def _raise_batch_ocr_http_error(exc: BatchOcrApplicationError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={"message": str(exc), "reason_code": exc.reason_code},
    ) from exc


@router.post(
    "/batch",
    response_model=BatchOcrDesktopSummaryModel,
    status_code=status.HTTP_202_ACCEPTED,
)
def submit_batch_ocr_documents(
    request: BatchOcrSubmitRequestModel,
    auth_context: AuthContext = GET_TASK_AUTH,
) -> BatchOcrDesktopSummaryModel:
    try:
        summary = submit_batch_ocr(
            file_ids=request.file_ids,
            source_batch_id=request.source_batch_id,
            locale=request.locale,
            auth_context=auth_context,
        )
    except BatchOcrApplicationError as exc:
        _raise_batch_ocr_http_error(exc)
    return BatchOcrDesktopSummaryModel.model_validate(summary)


@router.get(
    "/batch/{source_batch_id}",
    response_model=BatchOcrDesktopSummaryModel | BatchOcrTeamBotCompactModel,
)
def get_batch_ocr_summary(
    source_batch_id: str,
    item_status: Literal["failed", "requires_user_action", "abnormal"] | None = Query(None),
    auth_context: AuthContext = GET_TASK_AUTH,
) -> BatchOcrDesktopSummaryModel | BatchOcrTeamBotCompactModel:
    try:
        summary = get_batch_ocr(
            source_batch_id=source_batch_id,
            item_status=item_status,
            auth_context=auth_context,
        )
    except BatchOcrApplicationError as exc:
        _raise_batch_ocr_http_error(exc)
    if summary["view"] == "team_bot_compact":
        return BatchOcrTeamBotCompactModel.model_validate(summary)
    return BatchOcrDesktopSummaryModel.model_validate(summary)


@router.post(
    "/parse-invoice",
    response_model=OcrTaskAcceptedResponseContract,
    status_code=status.HTTP_202_ACCEPTED,
)
def parse_invoice_document(
    request: OcrParseInvoiceRequestContract,
    auth_context: AuthContext = PARSE_INVOICE_AUTH,
) -> OcrTaskAcceptedResponseContract:
    _assert_ocr_request_auth_match(
        actor_id=request.actor_id,
        role=request.role,
        channel=request.channel.value,
        company_id=request.company_id,
        auth_context=auth_context,
    )
    try:
        response = submit_invoice_ocr(request, auth_context=auth_context)
        # OCR 主动作一旦被状态机接受，就把“本次提交了什么、系统返回了什么”
        # 压缩写入短期 working set，供下一轮解释 why/what next 时直接复用。
        safe_record_action_memory_context(
            auth_context=auth_context,
            route_name="ocr.parse_invoice",
            request_payload=request.model_dump(mode="json"),
            response_payload=response.model_dump(mode="json"),
            submit_result="accepted",
        )
        return response
    except InvalidOcrRuntimeContextError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except OcrPromptReferenceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except SourceFileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except OcrChecksumDuplicateConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"reason_code": exc.reason_code},
        ) from exc


@router.post(
    "/confirm-fields",
    response_model=OcrConfirmParsedFieldsResponseContract,
    status_code=status.HTTP_202_ACCEPTED,
)
def confirm_fields(
    request: OcrConfirmParsedFieldsRequestContract,
    auth_context: AuthContext = CONFIRM_FIELDS_AUTH,
) -> OcrConfirmParsedFieldsResponseContract:
    _assert_ocr_request_auth_match(
        actor_id=request.actor_id,
        role=request.role,
        channel=request.channel.value,
        company_id=request.company_id,
        auth_context=auth_context,
    )
    try:
        response = submit_confirm_parsed_fields(request, auth_context=auth_context)
        # 确认字段成功后，短期记忆要立即反映最新 ticket/job 上下文，
        # 否则后续追问仍会看到旧的待确认快照。
        safe_record_action_memory_context(
            auth_context=auth_context,
            route_name="ocr.confirm_fields",
            request_payload=request.model_dump(mode="json"),
            response_payload=response.model_dump(mode="json"),
            submit_result="accepted",
        )
        return response
    except InvalidOcrRuntimeContextError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except OcrPromptReferenceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except ConfirmFieldsActionConflictError as exc:
        detail = _build_required_action_conflict_detail(exc)
        # 冲突/过期也要写短期记忆，但 submit_result 必须标成 rejected，
        # 这样主聊天只会把它当作“最近一次失败尝试”，不会误判为正式成功提交。
        safe_record_action_memory_context(
            auth_context=auth_context,
            route_name="ocr.confirm_fields",
            request_payload=request.model_dump(mode="json"),
            response_payload=detail,
            submit_result=_ocr_conflict_submit_result(detail),
        )
        raise HTTPException(
            status_code=_status_for_required_action_conflict(exc),
            detail=detail,
        ) from exc
    except ConfirmFieldsActionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.post(
    "/mark-invalid",
    response_model=OcrConfirmParsedFieldsResponseContract,
    status_code=status.HTTP_202_ACCEPTED,
)
def mark_invalid(
    request: OcrMarkInvalidRequestModel,
    auth_context: AuthContext = CONFIRM_FIELDS_AUTH,
) -> OcrConfirmParsedFieldsResponseContract:
    _assert_ocr_request_auth_match(
        actor_id=request.actor_id,
        role=request.role,
        channel=request.channel,
        company_id=request.company_id,
        auth_context=auth_context,
    )
    try:
        response = submit_mark_invalid(
            OcrMarkInvalidRequest(
                source_file_id=request.source_file_id,
                job_id=request.job_id,
                job_version=request.job_version,
                message_version=request.message_version,
                action_token=request.action_token,
                action_expires_at=request.action_expires_at,
                actor_id=request.actor_id,
                role=request.role,
                channel=request.channel,
                invalid_reason=request.invalid_reason,
                locale=request.locale,
                company_id=request.company_id,
            ),
            auth_context=auth_context,
        )
        # mark-invalid 也走同一份短期摘要协议，保证 OCR 各动作在会话窗口里
        # 的可解释字段保持一致，而不是每条 route 自己拼不同结构。
        safe_record_action_memory_context(
            auth_context=auth_context,
            route_name="ocr.mark_invalid",
            request_payload=request.model_dump(mode="json"),
            response_payload=response.model_dump(mode="json"),
            submit_result="accepted",
        )
        return response
    except InvalidOcrRuntimeContextError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except RequiredActionConflictError as exc:
        detail = _build_required_action_conflict_detail(exc)
        # 这里和 confirm-fields 一样，把 stale/conflict 快照保留下来，
        # 让后续用户追问能知道“为什么没生效”，而不是只拿到一个 409 就丢上下文。
        safe_record_action_memory_context(
            auth_context=auth_context,
            route_name="ocr.mark_invalid",
            request_payload=request.model_dump(mode="json"),
            response_payload=detail,
            submit_result=_ocr_conflict_submit_result(detail),
        )
        raise HTTPException(
            status_code=_status_for_required_action_conflict(exc),
            detail=detail,
        ) from exc
    except RequiredActionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.post(
    "/employee-team-action",
    response_model=OcrTaskSummaryResponseContract,
    status_code=status.HTTP_202_ACCEPTED,
)
def employee_team_action(
    request: OcrEmployeeTeamActionRequestContract,
    auth_context: AuthContext = EMPLOYEE_TEAM_ACTION_AUTH,
) -> OcrTaskSummaryResponseContract:
    _assert_ocr_request_auth_match(
        actor_id=request.actor_id,
        role=request.role,
        channel=request.channel.value,
        company_id=request.company_id,
        auth_context=auth_context,
    )
    if (
        auth_context.role not in {AppRole.EMPLOYEE, AppRole.DEPARTMENT_HEAD}
        or auth_context.channel is not Channel.TEAM_BOT
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="employee Teams OCR action requires employee-compatible team_bot context",
        )
    try:
        response = submit_employee_team_action(request, auth_context=auth_context)
        # Teams 员工入口是 PRD 里明确要求保留短期记忆的动作面之一，
        # 成功提交后要把 card/action/ticket 摘要落盘，便于跨回合延续解释链路。
        safe_record_action_memory_context(
            auth_context=auth_context,
            route_name="ocr.employee_team_action",
            request_payload=request.model_dump(mode="json"),
            response_payload=response.model_dump(mode="json"),
            submit_result="accepted",
        )
        return response
    except InvalidOcrRuntimeContextError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except RequiredActionConflictError as exc:
        detail = _build_required_action_conflict_detail(exc)
        # 员工端 token 过期、版本冲突等 reject 结果也要写入 working set，
        # 这样下一轮机器人才能基于最新拒绝原因提示用户刷新或重新领取卡片。
        safe_record_action_memory_context(
            auth_context=auth_context,
            route_name="ocr.employee_team_action",
            request_payload=request.model_dump(mode="json"),
            response_payload=detail,
            submit_result=_ocr_conflict_submit_result(detail),
        )
        raise HTTPException(
            status_code=_status_for_required_action_conflict(exc),
            detail=detail,
        ) from exc
    except RequiredActionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except SourceFileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.get(
    "/tasks/{job_id}",
    response_model=OcrTaskSummaryResponseContract,
)
def get_ocr_task_summary(
    request: Request,
    job_id: str,
    company_id: str | None = Query(None),
    auth_context: AuthContext = GET_TASK_AUTH,
) -> OcrTaskSummaryResponseContract:
    if company_id is not None and company_id != auth_context.company_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request company_id does not match auth context",
        )
    guarded_context = authorize_secondary_access(
        request=request,
        auth_context=auth_context,
        intent="ocr.task.read",
        required_actions=("task.view_self",),
        target=resolve_ocr_job_policy_target(
            company_id=auth_context.company_id,
            job_id=job_id,
        ),
    )
    try:
        return get_ocr_task(auth_context=guarded_context, job_id=job_id)
    except OcrTaskNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


def _ocr_conflict_submit_result(detail: dict[str, object]) -> str:
    reason_code = str(detail.get("internal_reason_code") or detail.get("reason_code") or "")
    if reason_code in {
        "message_version_mismatch",
        "job_version_mismatch",
        "object_version_mismatch",
        "expired",
        "superseded",
    }:
        return "stale_rejected"
    return "conflict_rejected"
