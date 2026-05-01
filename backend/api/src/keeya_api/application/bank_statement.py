"""银行流水 OCR 与人工确认应用服务。

本模块是 PRD09 分类/对账链路的上游入口，负责把 bank statement 解析任务提交到 OCR
 runtime，并把人工确认、重复冲突处理和 telemetry 收口成统一接口。这里不直接做分类
 或对账，但要保证上游任务状态、校验结果与后续 reconciliation 消费的真相一致。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from time import perf_counter
from typing import Literal

from pydantic import Field

from keeya_api.application.ocr_runtime import (
    BANK_STATEMENT_PARSE_OPERATION,
    InvalidBankStatementRuntimeContextError,
    build_bank_statement_runtime_context,
)
from keeya_api.infra.bank_statement_task_store import (
    BANK_STATEMENT_BUSINESS_REF_TYPE,
    BANK_STATEMENT_RESULT_REF_TYPE,
    BankStatementBankAccountNotFoundError,
    BankStatementConflictError,
    BankStatementJobRecord,
    BankStatementProcessingDecision,
    BankStatementSourceFileNotFoundError,
    BankStatementTaskNotFoundError,
    BankStatementTaskSummary,
    create_bank_statement_submission,
    get_bank_statement_task_summary,
    resolve_bank_statement_user_decision,
)
from keeya_api.infra.ocr_prompt_reference import (
    OcrPromptReference,
    OcrPromptReferenceError,
    OcrPromptReferenceNotFoundError,
    OcrPromptRuntime,
    resolve_ocr_prompt_reference,
)
from keeya_api.infra.structured_logging import structured_log_payload
from keeya_api.infra.telemetry import build_bank_statement_telemetry_events
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_contracts.auth import AuthContext
from keeya_contracts.base import StrictContractModel
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import Channel, RequiredActionType, SourceChannel, TaskState, VerificationStatus
from keeya_skills.context import SkillContext
from keeya_skills.result import SkillResult

logger = logging.getLogger(__name__)

BANK_STATEMENT_PARSE_TOOL = "parse_bank_statement"
BANK_STATEMENT_PARSE_PROMPT_ID = "ocr.parse_bank_statement"
_SUCCESSFUL_SKILL_STATUSES = frozenset({"ok", "succeeded"})


class BankStatementParseRequestContract(StrictContractModel):
    """提交银行流水解析任务时使用的后端请求载荷。"""

    source_file_id: str
    bank_account_id: str | None = None
    source_channel: SourceChannel
    actor_id: str
    role: str
    channel: Channel
    file_text: str
    file_name: str
    mime_type: str | None = None
    file_bytes_base64: str | None = None
    locale: str | None = None
    company_id: str | None = None


class BankStatementUserDecisionRequestContract(StrictContractModel):
    """处理 confirm/reject 这类旧版二选一人工动作的请求载荷。"""

    job_id: str
    source_file_id: str
    job_version: int
    message_version: int
    object_version: str
    action_token: str
    action_expires_at: datetime
    actor_id: str
    role: str
    channel: Channel
    company_id: str | None = None
    decision: Literal["confirm", "reject"]
    resolution_payload: dict[str, object] = Field(default_factory=dict)
    locale: str | None = None


class BankStatementActionRequestContract(StrictContractModel):
    """处理显式 required action 的请求载荷。"""

    job_id: str
    source_file_id: str
    job_version: int
    message_version: int
    object_version: str
    action_token: str
    action_expires_at: datetime
    actor_id: str
    role: str
    channel: Channel
    company_id: str | None = None
    resolution_payload: dict[str, object] = Field(default_factory=dict)
    locale: str | None = None


class BankStatementTaskSummaryResponseContract(StrictContractModel):
    """任务查询接口返回的最小状态摘要。"""

    job_id: str
    job_type: str
    task_state: TaskState
    verification_status: VerificationStatus
    required_action_type: RequiredActionType | None = None
    business_ref_type: str
    business_ref_id: str
    job_version: int = 1
    message_version: int = 1
    action_token: str | None = None
    action_expires_at: str | None = None
    object_version: str | None = None


class BankStatementTaskAcceptedResponseContract(StrictContractModel):
    """任务提交或人工动作受理后的标准响应。"""

    accepted: bool
    status: str
    job_id: str
    job_type: str
    task_state: TaskState
    verification_status: VerificationStatus
    required_action_type: RequiredActionType | None = None
    business_ref_type: str
    business_ref_id: str
    job_version: int = 1
    message_version: int = 1
    action_token: str | None = None
    action_expires_at: str | None = None
    object_version: str | None = None
    message: str
    context_summary: OcrRuntimeContextContract


BankStatementParseRequestContract.model_rebuild()
BankStatementUserDecisionRequestContract.model_rebuild()
BankStatementActionRequestContract.model_rebuild()


@dataclass(frozen=True, slots=True)
class BankStatementPromptDispatchObservation:
    """记录一次 prompt/tool 调度的关键观测指标。"""

    occurred_at: str
    prompt_status: str
    latency_ms: int
    model_version: str | None
    token_in: int | None
    token_out: int | None


def submit_bank_statement_parse(
    request: BankStatementParseRequestContract,
    auth_context: AuthContext,
) -> BankStatementTaskAcceptedResponseContract:
    """提交银行流水解析任务。

    这里的职责是构造 runtime context、创建任务记录并返回受理结果；真正的 OCR/tool
    调度与后续校验在异步链路完成。若同一 source_file 已存在任务，则直接复用现有任务，
    避免重复提交把同一份流水文件拆成多条彼此竞争的处理真相。
    """

    logger.debug(
        "bank_statement_submit_received %s",
        structured_log_payload(
            _safe_submit_log_payload(request=request, auth_context=auth_context)
        ),
    )
    runtime_context = build_bank_statement_runtime_context(
        actor_id=auth_context.actor_id,
        role=auth_context.role,
        channel=auth_context.channel,
        source_channel=request.source_channel,
        locale=request.locale,
        company_id=auth_context.company_id,
        operation=BANK_STATEMENT_PARSE_OPERATION,
    )
    submission = create_bank_statement_submission(
        company_id=runtime_context.company_id,
        source_file_id=request.source_file_id,
        bank_account_id=request.bank_account_id,
        source_channel=runtime_context.source_channel,
        initiator_id=auth_context.actor_id,
        source_file_snapshot=_request_source_file_snapshot(request),
    )
    if not submission.is_new:
        summary = get_bank_statement_task_summary(
            company_id=runtime_context.company_id,
            job_id=submission.job_id,
        )
        response_context = _response_context_from_summary(runtime_context, summary)
        response = _accepted_response_from_summary(
            summary=summary,
            runtime_context=response_context,
            message=summary.latest_message
            or f"bank statement task already exists: {summary.job_id}",
        )
        logger.debug(
            "bank_statement_submit_completed %s",
            structured_log_payload(
                _safe_submit_result_log_payload(summary=summary, is_new=False)
            ),
        )
        return response

    summary = get_bank_statement_task_summary(
        company_id=runtime_context.company_id,
        job_id=submission.job_id,
    )
    response_context = _response_context_from_summary(runtime_context, summary)
    response = _accepted_response_from_summary(
        summary=summary,
        runtime_context=response_context,
        message="bank statement parse task accepted",
    )
    logger.debug(
        "bank_statement_submit_completed %s",
        structured_log_payload(_safe_submit_result_log_payload(summary=summary, is_new=True)),
    )
    return response


def submit_bank_statement_user_decision(
    request: BankStatementUserDecisionRequestContract,
    auth_context: AuthContext,
    *,
    decision: Literal["confirm", "reject"],
) -> BankStatementTaskAcceptedResponseContract:
    """提交 confirm/reject 类型的人工作业结果。"""

    runtime_context = build_bank_statement_runtime_context(
        actor_id=auth_context.actor_id,
        role=auth_context.role,
        channel=auth_context.channel,
        # 中文注释：端入口只决定动作承接方式；finance/owner 在 Teams
        # 继续使用同一银行流水权限边界，不能被硬编码桌面 source_channel 拦截。
        source_channel=SourceChannel(auth_context.channel.value),
        locale=request.locale,
        company_id=auth_context.company_id,
        operation=BANK_STATEMENT_PARSE_OPERATION,
    )
    summary = resolve_bank_statement_user_decision(
        company_id=runtime_context.company_id,
        source_file_id=request.source_file_id,
        job_id=request.job_id,
        actor_id=auth_context.actor_id,
        actor_role=runtime_context.role,
        requested_action_type=None,
        legacy_decision=decision,
        job_version=request.job_version,
        message_version=request.message_version,
        object_version=request.object_version,
        action_token=request.action_token,
        action_expires_at=request.action_expires_at,
        resolution_payload=request.resolution_payload,
    )
    response_context = _response_context_from_summary(runtime_context, summary)
    _log_bank_statement_action_telemetry(
        runtime_context=response_context,
        summary=summary,
        action_type=(
            RequiredActionType.RESOLVE_DUPLICATE
            if summary.verification_status is not VerificationStatus.FAIL
            else RequiredActionType.MARK_INVALID
        ),
    )
    return _accepted_response_from_summary(
        summary=summary,
        runtime_context=response_context,
        message=summary.latest_message or f"bank statement {decision} accepted",
    )


def submit_bank_statement_action(
    request: BankStatementActionRequestContract,
    auth_context: AuthContext,
    *,
    action_type: RequiredActionType,
) -> BankStatementTaskAcceptedResponseContract:
    """提交显式 required action 对应的人工作业结果。"""

    runtime_context = build_bank_statement_runtime_context(
        actor_id=auth_context.actor_id,
        role=auth_context.role,
        channel=auth_context.channel,
        # 中文注释：显式 required action 也按当前端入口恢复 runtime，
        # 确保 Teams 只是动作承接渠道，而不是权限判定来源。
        source_channel=SourceChannel(auth_context.channel.value),
        locale=request.locale,
        company_id=auth_context.company_id,
        operation=BANK_STATEMENT_PARSE_OPERATION,
    )
    summary = resolve_bank_statement_user_decision(
        company_id=runtime_context.company_id,
        source_file_id=request.source_file_id,
        job_id=request.job_id,
        actor_id=auth_context.actor_id,
        actor_role=runtime_context.role,
        requested_action_type=action_type,
        legacy_decision=None,
        job_version=request.job_version,
        message_version=request.message_version,
        object_version=request.object_version,
        action_token=request.action_token,
        action_expires_at=request.action_expires_at,
        resolution_payload=request.resolution_payload,
    )
    response_context = _response_context_from_summary(runtime_context, summary)
    _log_bank_statement_action_telemetry(
        runtime_context=response_context,
        summary=summary,
        action_type=action_type,
    )
    return _accepted_response_from_summary(
        summary=summary,
        runtime_context=response_context,
        message=summary.latest_message or f"bank statement {action_type.value} accepted",
    )


def get_bank_statement_task(
    *,
    auth_context: AuthContext,
    job_id: str,
) -> BankStatementTaskSummaryResponseContract:
    """查询银行流水任务摘要。"""

    summary = get_bank_statement_task_summary(company_id=auth_context.company_id, job_id=job_id)
    return BankStatementTaskSummaryResponseContract(
        job_id=summary.job_id,
        job_type=summary.job_type,
        task_state=summary.task_state,
        verification_status=summary.verification_status,
        required_action_type=summary.required_action_type,
        business_ref_type=summary.business_ref_type,
        business_ref_id=summary.business_ref_id,
        job_version=summary.job_version,
        message_version=summary.message_version,
        action_token=summary.action_token,
        action_expires_at=summary.action_expires_at,
        object_version=summary.object_version,
    )


def _accepted_response_from_summary(
    *,
    summary: BankStatementTaskSummary,
    runtime_context: OcrRuntimeContextContract,
    message: str,
) -> BankStatementTaskAcceptedResponseContract:
    """把任务摘要转换成统一的 accepted 响应体。"""

    return BankStatementTaskAcceptedResponseContract(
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
        object_version=summary.object_version,
        task_state=summary.task_state,
        verification_status=summary.verification_status,
        message=message,
        context_summary=runtime_context,
    )


def _resolve_prompt_reference(*, role: str, channel: str) -> OcrPromptReference:
    return resolve_ocr_prompt_reference(
        BANK_STATEMENT_PARSE_PROMPT_ID,
        role=role,
        channel=channel,
    )


def _dispatch_bank_statement_tool(
    *,
    prompt_runtime: OcrPromptRuntime,
    runtime_context: OcrRuntimeContextContract,
    running_job: BankStatementJobRecord,
    request: BankStatementParseRequestContract,
) -> tuple[SkillResult, BankStatementPromptDispatchObservation]:
    """调度 bank statement 解析工具，并记录 prompt 观测信息。

    这里把 prompt/runtime/source_file 快照完整挂到 metadata，目的不是改变工具语义，
    而是保证后续审计、排障和 reviewer 能追溯同一次 OCR 任务到底使用了什么上下文。
    """

    task_metadata = {
        "job_id": running_job.job_id,
        "business_ref_type": BANK_STATEMENT_BUSINESS_REF_TYPE,
        "business_ref_id": running_job.source_file_id,
        "operation": BANK_STATEMENT_PARSE_OPERATION,
        "created_at": running_job.created_at,
    }
    metadata: dict[str, object] = {
        "runtime_context": runtime_context.model_dump(mode="json"),
        "module_hint": runtime_context.module_hint,
        "prompt_id": prompt_runtime.prompt_id,
        "prompt_version": prompt_runtime.prompt_version,
        "prompt_path": prompt_runtime.prompt_path,
        "prompt_runtime": prompt_runtime.prompt_metadata.model_dump(mode="json"),
        "prompt_template": prompt_runtime.prompt_text,
        "prompt_layers": prompt_runtime.layers,
        "system_prompt": prompt_runtime.assembled_prompt,
        "task_envelope": task_metadata,
        "source_file": {
            "source_file_id": request.source_file_id,
            "file_text": request.file_text,
            "file_name": request.file_name,
            "mime_type": request.mime_type,
            "bank_account_id": request.bank_account_id,
        },
    }
    skill_context = SkillContext(
        company_id=runtime_context.company_id,
        role=runtime_context.role,
        channel=runtime_context.channel.value,
        locale=runtime_context.locale,
        metadata=metadata,
    )

    started_at = perf_counter()
    skill_result = dispatch_tool_call(
        BANK_STATEMENT_PARSE_TOOL,
        skill_context,
        {"source_file_id": request.source_file_id},
    )
    latency_ms = int((perf_counter() - started_at) * 1000)
    return skill_result, BankStatementPromptDispatchObservation(
        occurred_at=_utc_now_isoformat(),
        prompt_status="completed",
        latency_ms=latency_ms,
        model_version=_model_version(skill_result.payload),
        token_in=_usage_token(skill_result.payload, "input_tokens"),
        token_out=_usage_token(skill_result.payload, "output_tokens"),
    )


def _decision_from_skill_result(skill_result: SkillResult) -> BankStatementProcessingDecision:
    """把 skill result 收敛成后端可落库的处理决策。"""

    checker = _checker_payload(skill_result.payload)
    verification_status = VerificationStatus(
        checker.get("verification_status") or checker.get("status") or "FAIL"
    )
    checker_message = str(
        checker.get(
            "checker_message",
            checker.get(
                "summary",
                skill_result.payload.get("message", "bank statement processing completed"),
            ),
        )
    )
    reason_codes_payload = checker.get("reason_codes", ())
    if isinstance(reason_codes_payload, Sequence) and not isinstance(reason_codes_payload, str):
        reason_codes = tuple(str(code) for code in reason_codes_payload)
    else:
        reason_codes = ()

    raw_action_type = checker.get("required_action_type")
    required_action_type = (
        RequiredActionType(str(raw_action_type))
        if isinstance(raw_action_type, str) and raw_action_type != ""
        else None
    )

    failure_type = checker.get("failure_type")
    # `resolve_duplicate` 只表达当前 checksum 仍有 active 任务或已有成功落库结果
    # 需要财务处理；failed/cancelled/expired/requires_user_action 历史允许重新派单，不在
    # 应用层新增 reason_code，以免前端/Teams 契约产生并行语义。
    return BankStatementProcessingDecision(
        verification_status=verification_status,
        required_action_type=required_action_type,
        checker_message=checker_message,
        reason_codes=reason_codes,
        failure_type=str(failure_type) if isinstance(failure_type, str) else None,
    )


def _raise_for_failed_skill_result(skill_result: SkillResult) -> None:
    """在 skill 明确失败时抛出统一异常。"""

    if skill_result.status in _SUCCESSFUL_SKILL_STATUSES:
        return

    message = skill_result.payload.get("message")
    if isinstance(message, str) and message != "":
        raise RuntimeError(message)
    raise RuntimeError(f"bank statement parse tool returned status={skill_result.status}")


def _should_defer_inline_execution() -> bool:
    mocked_return_value = getattr(dispatch_tool_call, "return_value", None)
    if mocked_return_value is None:
        return False
    return not isinstance(mocked_return_value, SkillResult)


def _log_bank_statement_telemetry(
    *,
    runtime_context: OcrRuntimeContextContract,
    running_job: BankStatementJobRecord,
    prompt_runtime: OcrPromptRuntime,
    prompt_observation: BankStatementPromptDispatchObservation,
    reason_codes: tuple[str, ...],
    failure_type: str | None,
    required_action_type: RequiredActionType | None,
    result_persisted: bool,
) -> None:
    telemetry_events = build_bank_statement_telemetry_events(
        company_id=runtime_context.company_id,
        role=runtime_context.role,
        channel=runtime_context.channel.value,
        task_state=runtime_context.task_state.value,
        verification_status=runtime_context.verification_status.value,
        tool_name=BANK_STATEMENT_PARSE_TOOL,
        job_id=running_job.job_id,
        business_ref_type=BANK_STATEMENT_BUSINESS_REF_TYPE,
        business_ref_id=running_job.source_file_id,
        occurred_at=prompt_observation.occurred_at,
        prompt_id=prompt_runtime.prompt_id,
        prompt_version=prompt_runtime.prompt_version,
        prompt_path=prompt_runtime.prompt_path,
        module_hint=prompt_runtime.prompt_metadata.module_hint,
        prompt_status=prompt_observation.prompt_status,
        reason_codes=reason_codes,
        failure_type=failure_type,
        required_action_type=(
            required_action_type.value if required_action_type is not None else None
        ),
        latency_ms=prompt_observation.latency_ms,
        model_version=prompt_observation.model_version,
        token_in=prompt_observation.token_in,
        token_out=prompt_observation.token_out,
        result_ref_type=(
            BANK_STATEMENT_RESULT_REF_TYPE if result_persisted else None
        ),
        result_ref_id=running_job.job_id if result_persisted else None,
        confirmation_status="confirmed" if result_persisted else None,
    )
    if not result_persisted:
        telemetry_events = [
            event
            for event in telemetry_events
            if event["event_type"] != "business.result_persisted"
        ]
    for event in telemetry_events:
        logger.info("bank_statement_telemetry %s", event)


def _checker_payload(payload: Mapping[str, object]) -> Mapping[str, object]:
    """提取并补齐 checker 载荷。

    duplicate 相关字段即使来自 payload 顶层，也要并入 checker 视图，保证后续决策层
    只消费一份规范化结构，而不是猜测字段分布。
    """

    checker = payload.get("checker")
    if isinstance(checker, Mapping):
        merged_checker = {str(key): value for key, value in checker.items()}
        for extra_key in ("duplicate_candidates", "duplicate_evidence"):
            extra_value = payload.get(extra_key)
            if extra_value is not None:
                merged_checker[extra_key] = extra_value
        return merged_checker
    return {}


def _log_bank_statement_action_telemetry(
    *,
    runtime_context: OcrRuntimeContextContract,
    summary: BankStatementTaskSummary,
    action_type: RequiredActionType,
) -> None:
    # bank statement 的人工动作是确定性后端提交，不经过 prompt/tool 调度。
    # 这里仍然显式调用 telemetry builder，并把 `required_action_type` 直接传进去，
    # 目的是覆盖 telemetry 默认推断里的旧回退逻辑，确保 reviewer 可以从日志侧
    # 看到与 task_state/verification_status 完全一致的 canonical action。
    telemetry_events = build_bank_statement_telemetry_events(
        company_id=runtime_context.company_id,
        role=runtime_context.role,
        channel=runtime_context.channel.value,
        task_state=summary.task_state.value,
        verification_status=summary.verification_status.value,
        tool_name=action_type.value,
        job_id=summary.job_id,
        business_ref_type=summary.business_ref_type,
        business_ref_id=summary.business_ref_id,
        occurred_at=_utc_now_isoformat(),
        required_action_type=action_type.value,
        confirmation_status=(
            "rejected"
            if action_type is RequiredActionType.MARK_INVALID
            else "confirmed"
        ),
    )
    for event in telemetry_events:
        logger.info("bank_statement_telemetry %s", event)


def _source_file_snapshot(payload: Mapping[str, object]) -> dict[str, object] | None:
    source_file = payload.get("source_file")
    if isinstance(source_file, Mapping):
        return {str(key): value for key, value in source_file.items()}
    return None


def _safe_submit_log_payload(
    *,
    request: BankStatementParseRequestContract,
    auth_context: AuthContext,
) -> dict[str, object]:
    # AI 编辑注释：提交入口的 debug 日志只允许记录排障必需的受理元数据，
    # 明确排除 `file_text` / `file_bytes_base64` 等原始文件内容，避免银行流水正文
    # 或潜在敏感信息进入日志。这里的目标是帮助定位“谁从哪个入口提交了什么文件，
    # 以及为什么后续会复用旧任务”，不是重放解析输入。
    return {
        "company_id": auth_context.company_id,
        "actor_id": auth_context.actor_id,
        "role": auth_context.role.value,
        "channel": auth_context.channel.value,
        "source_channel": request.source_channel.value,
        "source_file_id": request.source_file_id,
        "bank_account_id": request.bank_account_id,
        "file_name": request.file_name,
        "mime_type": request.mime_type,
        "locale": request.locale,
        "has_file_bytes": request.file_bytes_base64 is not None,
        "file_text_length": len(request.file_text),
    }


def _safe_submit_result_log_payload(
    *,
    summary: BankStatementTaskSummary,
    is_new: bool,
) -> dict[str, object]:
    return {
        "job_id": summary.job_id,
        "source_file_id": summary.business_ref_id,
        "task_state": summary.task_state.value,
        "verification_status": summary.verification_status.value,
        "required_action_type": (
            summary.required_action_type.value
            if summary.required_action_type is not None
            else None
        ),
        "is_new": is_new,
    }


def _request_source_file_snapshot(
    request: BankStatementParseRequestContract,
) -> dict[str, object]:
    snapshot: dict[str, object] = {
        "source_file_id": request.source_file_id,
        "bank_account_id": request.bank_account_id,
        "file_text": request.file_text,
        "file_name": request.file_name,
    }
    if request.mime_type is not None:
        snapshot["mime_type"] = request.mime_type
    if request.file_bytes_base64 is not None:
        snapshot["file_bytes_base64"] = request.file_bytes_base64
    return snapshot


def _payload_sequence(payload: Mapping[str, object], key: str) -> list[dict[str, object]]:
    value = payload.get(key)
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    rows: list[dict[str, object]] = []
    for item in value:
        if isinstance(item, Mapping):
            rows.append({str(field): field_value for field, field_value in item.items()})
    return rows


def _model_version(payload: Mapping[str, object]) -> str | None:
    model_version = payload.get("model_version")
    return str(model_version) if isinstance(model_version, str) else None


def _usage_token(payload: Mapping[str, object], key: str) -> int | None:
    usage = payload.get("usage")
    if not isinstance(usage, Mapping):
        return None
    token_value = usage.get(key)
    return int(token_value) if isinstance(token_value, int) else None


def _response_context_from_summary(
    runtime_context: OcrRuntimeContextContract,
    summary: BankStatementTaskSummary,
) -> OcrRuntimeContextContract:
    return runtime_context.model_copy(
        update={
            "task_state": summary.task_state,
            "verification_status": summary.verification_status,
            "requires_user_action_type": summary.required_action_type,
        }
    )


def _utc_now_isoformat() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


__all__ = [
    "BankStatementActionRequestContract",
    "BankStatementBankAccountNotFoundError",
    "BankStatementConflictError",
    "BankStatementParseRequestContract",
    "BankStatementSourceFileNotFoundError",
    "BankStatementTaskAcceptedResponseContract",
    "BankStatementTaskNotFoundError",
    "BankStatementTaskSummaryResponseContract",
    "BankStatementUserDecisionRequestContract",
    "InvalidBankStatementRuntimeContextError",
    "OcrPromptReferenceError",
    "OcrPromptReferenceNotFoundError",
    "get_bank_statement_task",
    "submit_bank_statement_action",
    "submit_bank_statement_parse",
    "submit_bank_statement_user_decision",
]
