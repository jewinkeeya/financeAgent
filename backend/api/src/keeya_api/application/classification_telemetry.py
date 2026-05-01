from __future__ import annotations

from collections.abc import Sequence

from keeya_api.infra.module_pipeline_telemetry import (
    ModulePipelineTelemetryConfig,
    build_module_pipeline_telemetry_events,
)

_CLASSIFICATION_TELEMETRY_CONFIG = ModulePipelineTelemetryConfig(
    module="classification",
    job_type="classification",
    result_ref_type="classification_batch",
)


def build_classification_pipeline_telemetry_events(
    *,
    company_id: str,
    role: str,
    channel: str,
    task_state: str,
    verification_status: str,
    tool_name: str,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    occurred_at: str,
    prompt_id: str | None = None,
    prompt_version: str | None = None,
    prompt_path: str | None = None,
    module_hint: str | None = None,
    prompt_status: str | None = None,
    reason_codes: Sequence[str] | None = None,
    reason_code: str | None = None,
    required_action_type: str | None = None,
    failure_type: str | None = None,
    latency_ms: int | None = None,
    model_version: str | None = None,
    token_in: int | None = None,
    token_out: int | None = None,
    error_code: str | None = None,
    result_ref_type: str | None = None,
    result_ref_id: str | None = None,
    confirmation_status: str | None = None,
) -> list[dict[str, object]]:
    """Build classification telemetry without running classification logic.

    中文注释：分类 Checker 的 PASS/WARN/FAIL 由上游业务层传入；本 wrapper
    只绑定 `classification` 模块身份并复用统一 telemetry schema，不能调用
    skill functions 或改写分类结果。
    """

    return build_module_pipeline_telemetry_events(
        config=_CLASSIFICATION_TELEMETRY_CONFIG,
        company_id=company_id,
        role=role,
        channel=channel,
        task_state=task_state,
        verification_status=verification_status,
        tool_name=tool_name,
        job_id=job_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        occurred_at=occurred_at,
        prompt_id=prompt_id,
        prompt_version=prompt_version,
        prompt_path=prompt_path,
        module_hint=module_hint,
        prompt_status=prompt_status,
        reason_codes=reason_codes,
        reason_code=reason_code,
        required_action_type=required_action_type,
        failure_type=failure_type,
        latency_ms=latency_ms,
        model_version=model_version,
        token_in=token_in,
        token_out=token_out,
        error_code=error_code,
        result_ref_type=result_ref_type,
        result_ref_id=result_ref_id,
        confirmation_status=confirmation_status,
    )
