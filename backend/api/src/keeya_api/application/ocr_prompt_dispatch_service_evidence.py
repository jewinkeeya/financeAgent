from __future__ import annotations

import logging

from keeya_api.application.ocr_prompt_dispatch_service_policy import (
    MARK_INVALID_TOOL,
    OcrPromptDispatchObservation,
    _required_action_value,
    _utc_now_isoformat,
)
from keeya_api.application.ocr_task_envelope import OcrTaskEnvelope
from keeya_api.infra.ocr_prompt_reference import OcrPromptReference, OcrPromptRuntime
from keeya_api.infra.ocr_task_store import PendingRequiredAction
from keeya_api.infra.telemetry import (
    OCR_PROMPT_EVENT_TYPES,
    build_ocr_prompt_completed_event,
    build_ocr_prompt_reference_log,
    build_ocr_task_correlation_log,
    build_ocr_telemetry_events,
)
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import RequestSource

logger = logging.getLogger(__name__)


def _ocr_logger() -> logging.Logger:
    # 历史 API 测试会 patch `keeya_api.application.ocr.logger` 观察 telemetry。
    # 拆分后仍从 facade 取 logger，保持 patch seam 稳定。
    from keeya_api.application import ocr as ocr_facade

    return ocr_facade.logger


def _log_ocr_prompt_completed(
    *,
    runtime_context: OcrRuntimeContextContract,
    task_envelope: OcrTaskEnvelope,
    role: str,
    channel: str,
    tool_name: str,
    prompt_runtime: OcrPromptRuntime,
    prompt_observation: OcrPromptDispatchObservation,
) -> None:
    # 成功态的 `prompt.completed` 与 verification/business.result_persisted
    # 共用最终 summary 口径，避免 confirm 链路出现 prompt 仍 pending 的矛盾日志。
    _ocr_logger().info(
        "ocr_telemetry %s",
        build_ocr_prompt_completed_event(
            company_id=runtime_context.company_id,
            role=role,
            channel=channel,
            tool_name=tool_name,
            job_id=task_envelope.job_id,
            business_ref_type=task_envelope.business_ref_type,
            business_ref_id=task_envelope.business_ref_id,
            occurred_at=prompt_observation.occurred_at,
            task_state=runtime_context.task_state.value,
            verification_status=runtime_context.verification_status.value,
            prompt_id=prompt_runtime.prompt_id,
            prompt_version=prompt_runtime.prompt_version,
            prompt_path=prompt_runtime.prompt_path,
            module_hint=prompt_runtime.prompt_metadata.module_hint or runtime_context.module_hint,
            prompt_status=prompt_observation.prompt_status,
            required_action_type=_required_action_value(runtime_context),
            latency_ms=prompt_observation.latency_ms,
            model_version=prompt_observation.model_version,
            token_in=prompt_observation.token_in,
            token_out=prompt_observation.token_out,
            reason_code=prompt_observation.reason_code,
            error_code=prompt_observation.error_code,
            failure_type=prompt_observation.failure_type,
        ),
    )


def _log_ocr_telemetry(
    *,
    runtime_context: OcrRuntimeContextContract,
    task_envelope: OcrTaskEnvelope,
    role: str,
    channel: str,
    tool_name: str,
    prompt_runtime: OcrPromptRuntime,
    prompt_observation: OcrPromptDispatchObservation,
) -> None:
    telemetry_events = [
        event
        for event in build_ocr_telemetry_events(
            company_id=runtime_context.company_id,
            role=role,
            channel=channel,
            task_state=runtime_context.task_state.value,
            verification_status=runtime_context.verification_status.value,
            tool_name=tool_name,
            job_id=task_envelope.job_id,
            business_ref_type=task_envelope.business_ref_type,
            business_ref_id=task_envelope.business_ref_id,
            occurred_at=task_envelope.occurred_at,
            prompt_id=prompt_runtime.prompt_id,
            prompt_version=prompt_runtime.prompt_version,
            prompt_path=prompt_runtime.prompt_path,
            module_hint=prompt_runtime.prompt_metadata.module_hint,
            prompt_status=prompt_observation.prompt_status,
            reason_codes=prompt_observation.reason_codes,
            reason_code=prompt_observation.reason_code,
            required_action_type=_required_action_value(runtime_context),
            failure_type=prompt_observation.failure_type,
            latency_ms=prompt_observation.latency_ms,
            model_version=prompt_observation.model_version,
            token_in=prompt_observation.token_in,
            token_out=prompt_observation.token_out,
            error_code=prompt_observation.error_code,
        )
        if event["event_type"] not in OCR_PROMPT_EVENT_TYPES
    ]
    for event in telemetry_events:
        _ocr_logger().info("ocr_telemetry %s", event)


def _log_ocr_task_correlation(
    *,
    runtime_context: OcrRuntimeContextContract,
    task_envelope: OcrTaskEnvelope,
    role: str,
    channel: str,
    tool_name: str,
) -> None:
    correlation_log = build_ocr_task_correlation_log(
        job_id=task_envelope.job_id,
        role=role,
        channel=channel,
        tool_name=tool_name,
        task_state=runtime_context.task_state.value,
        verification_status=runtime_context.verification_status.value,
        business_ref_type=task_envelope.business_ref_type,
        business_ref_id=task_envelope.business_ref_id,
        request_source=task_envelope.request_source,
        operation=task_envelope.operation,
        created_at=task_envelope.created_at,
        occurred_at=task_envelope.occurred_at,
    )
    _ocr_logger().info("ocr_task_correlation %s", correlation_log)


def _log_ocr_prompt_reference(
    *,
    role: str,
    channel: str,
    tool_name: str,
    task_envelope: OcrTaskEnvelope,
    prompt_reference: OcrPromptReference,
) -> None:
    prompt_log = build_ocr_prompt_reference_log(
        job_id=task_envelope.job_id,
        business_ref_type=task_envelope.business_ref_type,
        business_ref_id=task_envelope.business_ref_id,
        prompt_id=prompt_reference.prompt_id,
        prompt_version=prompt_reference.prompt_version,
        prompt_path=prompt_reference.path,
        tool_name=tool_name,
        role=role,
        channel=channel,
    )
    _ocr_logger().info("ocr_prompt_reference %s", prompt_log)


def _log_mark_invalid_telemetry(
    *,
    runtime_context: OcrRuntimeContextContract,
    pending_action: PendingRequiredAction,
    invalid_reason: str | None,
) -> None:
    telemetry_events = [
        event
        for event in build_ocr_telemetry_events(
            company_id=runtime_context.company_id,
            role=runtime_context.role,
            channel=runtime_context.channel.value,
            task_state=runtime_context.task_state.value,
            verification_status=runtime_context.verification_status.value,
            tool_name=MARK_INVALID_TOOL,
            job_id=pending_action.job_id,
            business_ref_type="source_file",
            business_ref_id=pending_action.source_file_id,
            occurred_at=_utc_now_isoformat(),
            reason_codes=((invalid_reason,) if invalid_reason else ()),
            required_action_type=_required_action_value(runtime_context),
            confirmation_status="rejected",
        )
        if event["event_type"] not in OCR_PROMPT_EVENT_TYPES
    ]
    for event in telemetry_events:
        _ocr_logger().info("ocr_telemetry %s", event)


def _log_mark_invalid_task_correlation(
    *,
    runtime_context: OcrRuntimeContextContract,
    pending_action: PendingRequiredAction,
) -> None:
    correlation_log = build_ocr_task_correlation_log(
        job_id=pending_action.job_id,
        role=runtime_context.role,
        channel=runtime_context.channel.value,
        tool_name=MARK_INVALID_TOOL,
        task_state=runtime_context.task_state.value,
        verification_status=runtime_context.verification_status.value,
        business_ref_type="source_file",
        business_ref_id=pending_action.source_file_id,
        request_source=(
            RequestSource.BOT_CARD.value
            if pending_action.source_channel.value == "team_bot"
            else RequestSource.PAGE_ACTION.value
        ),
        operation=MARK_INVALID_TOOL,
        created_at=pending_action.created_at,
        occurred_at=_utc_now_isoformat(),
    )
    _ocr_logger().info("ocr_task_correlation %s", correlation_log)
