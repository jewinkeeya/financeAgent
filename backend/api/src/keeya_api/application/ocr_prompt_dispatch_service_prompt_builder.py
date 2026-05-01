from __future__ import annotations

from collections.abc import Mapping
from time import perf_counter

from keeya_api.application.ocr_prompt_dispatch_service_evidence import _ocr_logger
from keeya_api.application.ocr_prompt_dispatch_service_policy import (
    OcrPromptDispatchObservation,
    _build_failed_prompt_dispatch_observation,
    _build_prompt_dispatch_observation,
    _required_action_value,
    _utc_now_isoformat,
)
from keeya_api.application.ocr_task_envelope import OcrTaskEnvelope
from keeya_api.infra.ocr_prompt_reference import OcrPromptRuntime
from keeya_api.infra.telemetry import (
    build_ocr_prompt_completed_event,
    build_ocr_prompt_requested_event,
)
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_skills.context import SkillContext
from keeya_skills.result import SkillResult


def _dispatch_ocr_tool(
    *,
    tool_name: str,
    prompt_runtime: OcrPromptRuntime,
    task_envelope: OcrTaskEnvelope,
    runtime_context: OcrRuntimeContextContract,
    role: str,
    channel: str,
    source_file_id: str,
    arguments: Mapping[str, object],
    extra_metadata: Mapping[str, object],
) -> tuple[SkillResult, OcrPromptDispatchObservation]:
    metadata: dict[str, object] = {
        "runtime_context": runtime_context.model_dump(mode="json"),
        "source_file_id": source_file_id,
        "module_hint": runtime_context.module_hint,
        "prompt_id": prompt_runtime.prompt_id,
        "prompt_version": prompt_runtime.prompt_version,
        "prompt_path": prompt_runtime.prompt_path,
        "prompt_runtime": prompt_runtime.prompt_metadata.model_dump(mode="json"),
        "prompt_template": prompt_runtime.prompt_text,
        "prompt_layers": prompt_runtime.layers,
        "system_prompt": prompt_runtime.assembled_prompt,
        "task_envelope": task_envelope.to_metadata(),
    }
    metadata.update(extra_metadata)
    skill_context = SkillContext(
        company_id=runtime_context.company_id,
        role=role,
        channel=channel,
        locale=runtime_context.locale,
        metadata=metadata,
    )
    _ocr_logger().info(
        "ocr_telemetry %s",
        build_ocr_prompt_requested_event(
            company_id=runtime_context.company_id,
            role=role,
            channel=channel,
            tool_name=tool_name,
            job_id=task_envelope.job_id,
            business_ref_type=task_envelope.business_ref_type,
            business_ref_id=task_envelope.business_ref_id,
            occurred_at=_utc_now_isoformat(),
            prompt_id=prompt_runtime.prompt_id,
            prompt_version=prompt_runtime.prompt_version,
            prompt_path=prompt_runtime.prompt_path,
            module_hint=prompt_runtime.prompt_metadata.module_hint or runtime_context.module_hint,
        ),
    )
    started_at = perf_counter()
    try:
        from keeya_api.application import ocr as ocr_facade

        skill_result = ocr_facade.dispatch_tool_call(tool_name, skill_context, arguments)
    except Exception as exc:
        latency_ms = int((perf_counter() - started_at) * 1000)
        prompt_observation = _build_failed_prompt_dispatch_observation(
            error=exc,
            latency_ms=latency_ms,
        )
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
                task_state=prompt_observation.task_state,
                verification_status=prompt_observation.verification_status,
                prompt_id=prompt_runtime.prompt_id,
                prompt_version=prompt_runtime.prompt_version,
                prompt_path=prompt_runtime.prompt_path,
                module_hint=(
                    prompt_runtime.prompt_metadata.module_hint or runtime_context.module_hint
                ),
                prompt_status=prompt_observation.prompt_status,
                required_action_type=prompt_observation.required_action_type,
                latency_ms=prompt_observation.latency_ms,
                model_version=prompt_observation.model_version,
                token_in=prompt_observation.token_in,
                token_out=prompt_observation.token_out,
                reason_code=prompt_observation.reason_code,
                error_code=prompt_observation.error_code,
                failure_type=prompt_observation.failure_type,
            ),
        )
        raise
    latency_ms = int((perf_counter() - started_at) * 1000)
    # confirm API 的最终状态只有在 resolution 之后才可信；
    # dispatch 成功后只返回 observation，由上层在 summary 收口后统一发射。
    prompt_observation = _build_prompt_dispatch_observation(
        skill_result=skill_result,
        latency_ms=latency_ms,
        default_task_state=runtime_context.task_state.value,
        default_verification_status=runtime_context.verification_status.value,
        default_required_action_type=_required_action_value(runtime_context),
    )
    return skill_result, prompt_observation
