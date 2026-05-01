from __future__ import annotations

import hashlib
from datetime import date

from fastapi import HTTPException, status

from keeya_api.infra.classification_task_store import (
    CLASSIFICATION_BUSINESS_REF_TYPE,
    CLASSIFICATION_JOB_TYPE,
    RECONCILIATION_BUSINESS_REF_TYPE,
    RECONCILIATION_JOB_TYPE,
    ClassificationTaskSubmission,
    create_classification_task_submission,
    current_classification_task_message_version,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.base import StrictContractModel
from keeya_contracts.shared import MatchInvoiceRequestContract, RunClassificationRequestContract
from keeya_domain import (
    AppRole,
    RequestSource,
    SourceChannel,
    TaskState,
    VerificationStatus,
)

CLASSIFICATION_ACTIVE_PREFIX = "classification:v1:p:"
CLASSIFICATION_SOURCE_PREFIX = "classification:v1:s:"
RECONCILIATION_ACTIVE_PREFIX = "reconciliation:v1:"
RECONCILIATION_SOURCE_PREFIX = "reconciliation:v1:s:"
TERMINAL_JOB_ID_PLACEHOLDER = "0" * 36
REQUEST_SOURCE_BY_SOURCE_CHANNEL = {
    SourceChannel.DESKTOP: RequestSource.PAGE_ACTION,
    SourceChannel.TEAM_BOT: RequestSource.BOT_CARD,
    SourceChannel.SHARE: RequestSource.WEBHOOK,
    SourceChannel.SYSTEM: RequestSource.SCHEDULER,
}


class ClassificationTaskAcceptedResponseContract(StrictContractModel):
    accepted: bool
    status: str
    job_id: str
    job_type: str
    task_state: TaskState
    verification_status: VerificationStatus
    business_ref_type: str
    business_ref_id: str
    job_version: int
    message_version: int
    message: str


def submit_classification_task(
    request: RunClassificationRequestContract,
    auth_context: AuthContext,
) -> ClassificationTaskAcceptedResponseContract:
    _assert_async_task_actor(
        auth_context=auth_context,
        required_action="classification.run",
    )
    _assert_company_scope(auth_context=auth_context, company_id=request.company_id)
    active_dedupe_key = build_classification_active_dedupe_key(
        period_from=request.period_from,
        period_to=request.period_to,
    )
    _assert_dedupe_key_lengths(active_dedupe_key)
    business_ref_id = _short_business_ref("cls", active_dedupe_key)
    submission = create_classification_task_submission(
        company_id=request.company_id,
        initiator_id=auth_context.actor_id,
        source_channel=_source_channel_from_auth_context(auth_context),
        job_type=CLASSIFICATION_JOB_TYPE,
        business_ref_type=CLASSIFICATION_BUSINESS_REF_TYPE,
        business_ref_id=business_ref_id,
        active_dedupe_key=active_dedupe_key,
        accepted_message="classification task accepted",
    )
    return _build_accepted_response(
        submission=submission,
        job_type=CLASSIFICATION_JOB_TYPE,
        business_ref_type=CLASSIFICATION_BUSINESS_REF_TYPE,
        business_ref_id=business_ref_id,
        new_message="classification task accepted",
        reused_message=f"classification task already active: {submission.job_id}",
    )


def submit_reconciliation_task(
    request: MatchInvoiceRequestContract,
    auth_context: AuthContext,
) -> ClassificationTaskAcceptedResponseContract:
    _assert_async_task_actor(
        auth_context=auth_context,
        required_action="reconciliation.run",
    )
    _assert_company_scope(auth_context=auth_context, company_id=request.company_id)
    active_dedupe_key = build_reconciliation_active_dedupe_key(request)
    _assert_dedupe_key_lengths(active_dedupe_key)
    business_ref_id = _short_business_ref("rec", active_dedupe_key)
    submission = create_classification_task_submission(
        company_id=request.company_id,
        initiator_id=auth_context.actor_id,
        source_channel=_source_channel_from_auth_context(auth_context),
        job_type=RECONCILIATION_JOB_TYPE,
        business_ref_type=RECONCILIATION_BUSINESS_REF_TYPE,
        business_ref_id=business_ref_id,
        active_dedupe_key=active_dedupe_key,
        accepted_message="reconciliation task accepted",
    )
    return _build_accepted_response(
        submission=submission,
        job_type=RECONCILIATION_JOB_TYPE,
        business_ref_type=RECONCILIATION_BUSINESS_REF_TYPE,
        business_ref_id=business_ref_id,
        new_message="reconciliation task accepted",
        reused_message=f"reconciliation task already active: {submission.job_id}",
    )


def validate_reconciliation_task_scope(request: MatchInvoiceRequestContract) -> None:
    # router 在二次鉴权前只验证 async scope 组合和 dedupe 长度；
    # 不读取业务对象、不写 jobs，避免非法 scope 被对象鉴权抢先改写成 403/404。
    active_dedupe_key = build_reconciliation_active_dedupe_key(request)
    _assert_dedupe_key_lengths(active_dedupe_key)


def build_classification_active_dedupe_key(*, period_from: str, period_to: str) -> str:
    normalized_period_from = _normalize_iso_date(period_from, field_name="period_from")
    normalized_period_to = _normalize_iso_date(period_to, field_name="period_to")
    if normalized_period_from > normalized_period_to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="period_from must be earlier than or equal to period_to",
        )
    return (
        f"{CLASSIFICATION_ACTIVE_PREFIX}{normalized_period_from}:"
        f"{normalized_period_to}:active"
    )


def build_reconciliation_active_dedupe_key(request: MatchInvoiceRequestContract) -> str:
    has_approval = request.approval_ticket_id is not None
    has_transaction = request.transaction_id is not None
    if request.batch_mode and (has_approval or has_transaction):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "async reconciliation batch scope cannot include approval_ticket_id "
                "or transaction_id"
            ),
        )
    if has_approval and has_transaction:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="async reconciliation requires approval-only, transaction-only, or batch scope",
        )
    if request.batch_mode:
        return f"{RECONCILIATION_ACTIVE_PREFIX}b:active"
    if has_approval:
        approval_id = str(request.approval_ticket_id)
        return f"{RECONCILIATION_ACTIVE_PREFIX}a:{len(approval_id)}:{approval_id}:active"
    if has_transaction:
        transaction_id = str(request.transaction_id)
        return f"{RECONCILIATION_ACTIVE_PREFIX}t:{len(transaction_id)}:{transaction_id}:active"
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=(
            "async reconciliation requires approval_ticket_id, transaction_id, "
            "or batch_mode=true"
        ),
    )


def parse_len_prefixed_scope(scope_payload: str, *, dedupe_key: str) -> tuple[str, str]:
    scope_kind, separator, remainder = scope_payload.partition(":")
    if separator != ":" or scope_kind not in {"a", "t"}:
        raise ValueError(f"invalid reconciliation dedupe key: {dedupe_key}")
    length_text, separator, value_and_tail = remainder.partition(":")
    if separator != ":" or not length_text.isdigit():
        raise ValueError(f"invalid reconciliation dedupe key: {dedupe_key}")
    expected_length = int(length_text)
    if len(value_and_tail) != expected_length:
        raise ValueError(f"invalid reconciliation dedupe key: {dedupe_key}")
    return scope_kind, value_and_tail


def parse_len_prefixed_value(payload: str, *, dedupe_key: str) -> tuple[str, str]:
    # source_file_id 不依赖“没有冒号”这类隐含约定，source intake key
    # 使用长度前缀，返回 value 与剩余 payload 给 promoter 继续解析。
    length_text, separator, remainder = payload.partition(":")
    if separator != ":" or not length_text.isdigit():
        raise ValueError(f"invalid classification dedupe key: {dedupe_key}")
    value_length = int(length_text)
    if len(remainder) < value_length:
        raise ValueError(f"invalid classification dedupe key: {dedupe_key}")
    value = remainder[:value_length]
    suffix = remainder[value_length:]
    return value, suffix


def _build_accepted_response(
    *,
    submission: ClassificationTaskSubmission,
    job_type: str,
    business_ref_type: str,
    business_ref_id: str,
    new_message: str,
    reused_message: str,
) -> ClassificationTaskAcceptedResponseContract:
    # accepted envelope 保持 application-local，避免为了异步入口扩大共享契约。
    # 重复提交只复用当前活跃 job，不新增 accepted notification，因此
    # message_version 保持第一次受理时的稳定版本。
    return ClassificationTaskAcceptedResponseContract(
        accepted=True,
        status="accepted",
        job_id=submission.job_id,
        job_type=job_type,
        task_state=submission.task_state,
        verification_status=VerificationStatus.PENDING,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        job_version=1,
        message_version=current_classification_task_message_version(submission.job_id),
        message=new_message if submission.is_new else reused_message,
    )


def _assert_async_task_actor(*, auth_context: AuthContext, required_action: str) -> None:
    if auth_context.share_scope is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="share scoped session cannot access this route",
        )
    if required_action not in auth_context.allowed_actions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="required action is not allowed",
        )
    if auth_context.role not in {AppRole.FINANCE, AppRole.SYSTEM}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="write access is restricted for this target",
        )


def _assert_company_scope(*, auth_context: AuthContext, company_id: str) -> None:
    if auth_context.role is AppRole.SYSTEM:
        return
    if company_id != auth_context.company_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request company_id does not match auth context",
        )


def _source_channel_from_auth_context(auth_context: AuthContext) -> SourceChannel:
    if auth_context.role is AppRole.SYSTEM:
        return SourceChannel.SYSTEM
    return SourceChannel(auth_context.channel.value)


def _assert_dedupe_key_lengths(active_dedupe_key: str) -> None:
    terminal_candidate = (
        f"{active_dedupe_key[: -len(':active')]}:succeeded:{TERMINAL_JOB_ID_PLACEHOLDER}"
    )
    if len(active_dedupe_key) > 255 or len(terminal_candidate) > 255:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="classification task dedupe scope exceeds 255 characters",
        )


def _short_business_ref(prefix: str, active_dedupe_key: str) -> str:
    digest = hashlib.sha256(active_dedupe_key.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}:{digest}"


def _normalize_iso_date(value: str, *, field_name: str) -> str:
    # classification task 的 request scope 会写入可逆 dedupe key；
    # 这里只接受规范日期，避免冒号或时间部分破坏 worker 端解析边界。
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"{field_name} must be an ISO date in YYYY-MM-DD format",
        ) from exc
    normalized = parsed.isoformat()
    if value != normalized:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"{field_name} must be an ISO date in YYYY-MM-DD format",
        )
    return normalized
