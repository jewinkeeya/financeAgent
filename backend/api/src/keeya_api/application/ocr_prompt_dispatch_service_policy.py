from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from keeya_api.infra.ocr_prompt_reference import (
    OcrPromptReference,
    OcrPromptReferenceNotFoundError,
)
from keeya_api.infra.ocr_task_store import OcrJobRecord, OcrProcessingDecision
from keeya_api.infra.telemetry import OCR_PROMPT_STATUS_COMPLETED, OCR_PROMPT_STATUS_ERROR
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import RequiredActionType, TaskState, VerificationStatus
from keeya_skills.result import SkillResult

PARSE_INVOICE_TOOL = "parse_invoice_document"
CONFIRM_FIELDS_TOOL = "confirm_parsed_fields"
MARK_INVALID_TOOL = "mark_invalid"
OCR_PROMPT_ID_BY_TOOL_NAME = {
    PARSE_INVOICE_TOOL: "ocr.parse_invoice_document",
    CONFIRM_FIELDS_TOOL: "ocr.confirm_parsed_fields",
}


@dataclass(frozen=True, slots=True)
class OcrPromptDispatchObservation:
    occurred_at: str
    task_state: str
    verification_status: str
    prompt_status: str
    latency_ms: int
    model_version: str | None
    token_in: int | None
    token_out: int | None
    required_action_type: str | None
    reason_codes: tuple[str, ...]
    reason_code: str | None
    failure_type: str | None
    error_code: str | None


def _decision_from_skill_result(skill_result: SkillResult) -> OcrProcessingDecision:
    checker = _checker_payload(skill_result.payload)
    verification_status = VerificationStatus(checker.get("verification_status", "FAIL"))
    action_value = checker.get("required_action_type")
    required_action_type = (
        RequiredActionType(action_value)
        if isinstance(action_value, str)
        else None
    )
    checker_message = str(
        checker.get(
            "checker_message",
            skill_result.payload.get("message", "OCR processing completed"),
        )
    )
    reason_codes_payload = checker.get("reason_codes", ())
    if isinstance(reason_codes_payload, Sequence) and not isinstance(
        reason_codes_payload,
        str,
    ):
        reason_codes = tuple(str(code) for code in reason_codes_payload)
    else:
        reason_codes = ()
    return OcrProcessingDecision(
        verification_status=verification_status,
        required_action_type=required_action_type,
        checker_message=checker_message,
        reason_codes=reason_codes,
    )


def _checker_payload(payload: Mapping[str, object]) -> Mapping[str, object]:
    checker = payload.get("checker")
    if isinstance(checker, Mapping):
        return checker
    return {}


def _response_context_from_job(
    runtime_context: OcrRuntimeContextContract,
    job: OcrJobRecord,
    *,
    required_action_type: RequiredActionType | None,
) -> OcrRuntimeContextContract:
    return runtime_context.model_copy(
        update={
            "task_state": job.task_state,
            "verification_status": job.verification_status,
            "requires_user_action_type": required_action_type,
        }
    )


def _resolve_ocr_prompt_reference(
    tool_name: str,
    *,
    role: str,
    channel: str,
) -> OcrPromptReference:
    prompt_id = OCR_PROMPT_ID_BY_TOOL_NAME.get(tool_name)
    if prompt_id is None:
        raise OcrPromptReferenceNotFoundError(
            f"unsupported OCR tool_name for prompt reference: {tool_name}"
        )
    from keeya_api.application import ocr as ocr_facade

    return ocr_facade.resolve_ocr_prompt_reference(
        prompt_id,
        role=role,
        channel=channel,
    )


def _build_prompt_dispatch_observation(
    *,
    skill_result: SkillResult,
    latency_ms: int,
    default_task_state: str,
    default_verification_status: str,
    default_required_action_type: str | None,
) -> OcrPromptDispatchObservation:
    checker = _checker_payload(skill_result.payload)
    verification_status = str(
        checker.get("verification_status", default_verification_status)
    )
    required_action_type = checker.get("required_action_type")
    resolved_required_action_type = (
        str(required_action_type)
        if required_action_type is not None
        else default_required_action_type
    )
    reason_codes_payload = checker.get("reason_codes")
    reason_codes: list[str] = []
    reason_code: str | None = None
    if isinstance(reason_codes_payload, Sequence) and not isinstance(reason_codes_payload, str):
        for code in reason_codes_payload:
            reason_codes.append(str(code))
        if reason_codes:
            reason_code = reason_codes[0]

    usage = skill_result.payload.get("usage")
    token_in: int | None = None
    token_out: int | None = None
    if isinstance(usage, Mapping):
        token_in = _coerce_optional_int(usage.get("input_tokens"))
        token_out = _coerce_optional_int(usage.get("output_tokens"))

    model_version = skill_result.payload.get("model_version")
    failure_type = checker.get("failure_type")
    return OcrPromptDispatchObservation(
        occurred_at=_utc_now_isoformat(),
        task_state=_task_state_for_prompt_completion(
            verification_status=verification_status,
            required_action_type=resolved_required_action_type,
            default_task_state=default_task_state,
        ),
        verification_status=verification_status,
        prompt_status=OCR_PROMPT_STATUS_COMPLETED,
        latency_ms=latency_ms,
        model_version=str(model_version) if model_version is not None else None,
        token_in=token_in,
        token_out=token_out,
        required_action_type=resolved_required_action_type,
        reason_codes=tuple(reason_codes),
        reason_code=reason_code,
        failure_type=str(failure_type) if failure_type is not None else None,
        error_code=None,
    )


def _build_failed_prompt_dispatch_observation(
    *,
    error: Exception,
    latency_ms: int,
) -> OcrPromptDispatchObservation:
    return OcrPromptDispatchObservation(
        occurred_at=_utc_now_isoformat(),
        task_state=TaskState.FAILED.value,
        verification_status=VerificationStatus.FAIL.value,
        prompt_status=OCR_PROMPT_STATUS_ERROR,
        latency_ms=latency_ms,
        model_version=None,
        token_in=None,
        token_out=None,
        required_action_type=None,
        reason_codes=(),
        reason_code=None,
        failure_type=None,
        error_code=type(error).__name__,
    )


def _coerce_optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _required_action_value(
    runtime_context: OcrRuntimeContextContract,
) -> str | None:
    required_action_type = runtime_context.requires_user_action_type
    if required_action_type is None:
        return None
    return required_action_type.value


def _task_state_for_prompt_completion(
    *,
    verification_status: str,
    required_action_type: str | None,
    default_task_state: str,
) -> str:
    if verification_status == VerificationStatus.PASS.value:
        return TaskState.SUCCEEDED.value
    if required_action_type is not None:
        return TaskState.REQUIRES_USER_ACTION.value
    return default_task_state


def _utc_now_isoformat() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
