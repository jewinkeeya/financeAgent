from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from keeya_api.config import MODEL_TOKEN_COST_USD_PER_1M, TOKEN_COST_QUANT
from keeya_contracts.shared import TelemetryEventContract
from keeya_domain import Channel, RequiredActionType, TaskState, VerificationStatus

MODULE_PIPELINE_FORMAL_EVENT_TYPES: tuple[str, ...] = (
    "task.created",
    "task.state_changed",
    "prompt.requested",
    "prompt.completed",
    "verification.completed",
    "business.result_persisted",
    "task.state_changed",
)


class ModuleTelemetryCostManifestError(ValueError):
    """Raised when model cost metadata is absent or malformed."""


@dataclass(frozen=True, slots=True)
class ModulePipelineTelemetryConfig:
    module: str
    job_type: str
    result_ref_type: str


def compute_cost_usd(model: str, token_in: int, token_out: int) -> Decimal:
    """按 manifest/config 单价计算 USD 成本，未知模型必须显式失败。

    中文注释：成本字段会进入 telemetry JSON 并参与跨模块聚合；如果模型单价
    未配置，继续使用 fallback 会制造错误成本事实。因此这里 fail closed，并把
    错误指向唯一允许维护价格的 manifest/config 字段。
    """

    price = MODEL_TOKEN_COST_USD_PER_1M.get(model)
    if price is None:
        raise _cost_manifest_error(model)
    try:
        input_usd = price.input_usd
        output_usd = price.output_usd
    except AttributeError as exc:
        raise _cost_manifest_error(model) from exc
    if not isinstance(input_usd, Decimal) or not isinstance(output_usd, Decimal):
        raise _cost_manifest_error(model)
    return (
        (Decimal(token_in) * input_usd + Decimal(token_out) * output_usd)
        / Decimal(1_000_000)
    ).quantize(TOKEN_COST_QUANT)


def build_module_pipeline_telemetry_events(
    *,
    config: ModulePipelineTelemetryConfig,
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
    required_action_type: str | RequiredActionType | None = None,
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
    """Build the shared module pipeline telemetry event chain.

    中文注释：这个 builder 只记录观测字段，不执行分类、对账、审批或 OCR 业务逻辑；
    `verification_status` 与 `reason_code(s)` 必须由调用方的 Checker / 业务层提供，
    这里仅透传到统一 schema，避免 telemetry 变成新的业务判定来源。
    """

    final_task_state = TaskState(task_state)
    final_verification_status = VerificationStatus(verification_status)
    resolved_required_action_type = _required_action_type_or_none(required_action_type)
    normalized_reason_codes = [str(code) for code in reason_codes or ()]
    normalized_latency_ms = (
        non_negative_int(latency_ms) if latency_ms is not None else None
    )
    normalized_module_hint = module_hint or config.module
    normalized_result_ref_type = result_ref_type or config.result_ref_type

    return [
        build_task_telemetry_event(
            module=config.module,
            event_type="task.created",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=TaskState.QUEUED,
            verification_status=VerificationStatus.PENDING,
            extra_fields={"job_type": config.job_type},
        ),
        build_task_telemetry_event(
            module=config.module,
            event_type="task.state_changed",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=TaskState.RUNNING,
            verification_status=VerificationStatus.PENDING,
            extra_fields={
                "previous_task_state": TaskState.QUEUED.value,
                "next_task_state": TaskState.RUNNING.value,
            },
        ),
        build_task_telemetry_event(
            module=config.module,
            event_type="prompt.requested",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=TaskState.RUNNING,
            verification_status=VerificationStatus.PENDING,
            extra_fields={
                "prompt_id": prompt_id,
                "prompt_version": prompt_version,
                "prompt_path": prompt_path,
                "module_hint": normalized_module_hint,
            },
        ),
        build_task_telemetry_event(
            module=config.module,
            event_type="prompt.completed",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=final_task_state,
            verification_status=final_verification_status,
            required_action_type=resolved_required_action_type,
            failure_type=failure_type,
            extra_fields={
                "prompt_id": prompt_id,
                "prompt_version": prompt_version,
                "prompt_path": prompt_path,
                "module_hint": normalized_module_hint,
                "prompt_status": prompt_status,
                "latency_ms": normalized_latency_ms,
                "model_version": model_version,
                "token_in": token_in,
                "token_out": token_out,
                "reason_code": reason_code,
                "error_code": error_code,
            },
        ),
        build_task_telemetry_event(
            module=config.module,
            event_type="verification.completed",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=final_task_state,
            verification_status=final_verification_status,
            required_action_type=resolved_required_action_type,
            reason_codes=normalized_reason_codes,
            failure_type=failure_type,
            extra_fields={"reason_code": reason_code},
        ),
        build_task_telemetry_event(
            module=config.module,
            event_type="business.result_persisted",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=final_task_state,
            verification_status=final_verification_status,
            required_action_type=resolved_required_action_type,
            extra_fields={
                "result_ref_type": normalized_result_ref_type,
                "result_ref_id": result_ref_id,
                "confirmation_status": confirmation_status,
            },
        ),
        build_task_telemetry_event(
            module=config.module,
            event_type="task.state_changed",
            occurred_at=occurred_at,
            company_id=company_id,
            role=role,
            channel=channel,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            tool_name=tool_name,
            task_state=final_task_state,
            verification_status=final_verification_status,
            required_action_type=resolved_required_action_type,
            extra_fields={
                "previous_task_state": TaskState.RUNNING.value,
                "next_task_state": final_task_state.value,
            },
        ),
    ]


def build_task_telemetry_event(
    *,
    module: str,
    event_type: str,
    occurred_at: str,
    company_id: str,
    role: str,
    channel: str,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    tool_name: str | None,
    task_state: TaskState,
    verification_status: VerificationStatus,
    required_action_type: RequiredActionType | None = None,
    reason_codes: list[str] | None = None,
    failure_type: str | None = None,
    extra_fields: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build one telemetry event and inject cost when complete usage is present."""

    event = TelemetryEventContract(
        event_id=str(uuid4()),
        event_type=event_type,
        occurred_at=occurred_at,
        company_ref=company_id,
        role=role,
        channel=Channel(channel),
        module=module,
        job_id=job_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        tool_name=tool_name,
        task_state=task_state,
        verification_status=verification_status,
        required_action_type=required_action_type,
        reason_codes=reason_codes,
        failure_type=failure_type,
    ).model_dump(mode="json", exclude_none=True)
    for key, value in (extra_fields or {}).items():
        if value is not None:
            event[key] = value
    inject_cost_usd(event)
    return event


def inject_cost_usd(event: dict[str, object]) -> None:
    """Add JSON-safe cost metadata when model and usage fields are complete."""

    model = _event_str(event.get("model_version") or event.get("model"))
    token_in = _event_int(event.get("token_in"))
    token_out = _event_int(event.get("token_out"))
    if model is None or token_in is None or token_out is None:
        return
    # 中文注释：完整 usage 一旦出现就必须使用严格 manifest 单价；未知模型不能
    # 被静默降级为默认单价，否则成本聚合会把配置缺口误报成真实 USD 成本。
    event["cost_usd"] = format_cost_usd(compute_cost_usd(model, token_in, token_out))


def format_cost_usd(cost_usd: Decimal) -> str:
    """Serialize Decimal cost with fixed precision for JSON payloads."""

    return format(cost_usd.quantize(TOKEN_COST_QUANT), "f")


def telemetry_occurred_at(value: datetime) -> str:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def non_negative_int(value: int) -> int:
    return max(0, int(value))


def metadata_dict(value: object) -> dict[str, object]:
    if isinstance(value, dict):
        return value
    return {}


def _required_action_type_or_none(
    value: str | RequiredActionType | None,
) -> RequiredActionType | None:
    if value is None:
        return None
    if isinstance(value, RequiredActionType):
        return value
    return RequiredActionType(value)


def _cost_manifest_error(model: str) -> ModuleTelemetryCostManifestError:
    return ModuleTelemetryCostManifestError(
        "telemetry model cost manifest missing or invalid: "
        f"MODEL_TOKEN_COST_USD_PER_1M[{model}].input_usd/output_usd"
    )


def _event_str(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _event_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None
