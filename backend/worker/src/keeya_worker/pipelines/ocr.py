from collections.abc import Sequence
from typing import Literal, NotRequired, TypedDict

from keeya_domain.jobs import JobState
from keeya_domain.shared import Channel, VerificationStatus
from keeya_worker.runtime.jobs import WorkerEvent, build_job_summary, build_worker_events

OcrRequiredActionType = Literal["confirm_fields", "upload_missing_file"]
OcrFailureType = Literal[
    "legal_field_review_required",
    "core_field_missing",
    "non_formal_document",
    "amount_triangle_mismatch",
    "balance_warning",
    "empty_statement",
]


class OcrVerificationEventDetails(TypedDict):
    verification_status: VerificationStatus
    reason_codes: list[str]
    required_action_type: NotRequired[OcrRequiredActionType]
    failure_type: NotRequired[OcrFailureType]


def build_ocr_verification_event_details(
    *,
    verification_status: VerificationStatus,
    reason_codes: Sequence[str] | None = None,
    required_action_type: OcrRequiredActionType | None = None,
    failure_type: OcrFailureType | None = None,
) -> OcrVerificationEventDetails:
    normalized_reason_codes = list(reason_codes or [])

    if verification_status is VerificationStatus.PENDING:
        raise ValueError("OCR verification events require PASS, WARN, or FAIL status")

    if verification_status is VerificationStatus.PASS:
        if required_action_type is not None or failure_type is not None:
            raise ValueError(
                "PASS OCR verification events cannot include required_action_type or failure_type"
            )
        return {
            "verification_status": verification_status,
            "reason_codes": normalized_reason_codes,
        }

    if not normalized_reason_codes:
        raise ValueError("WARN and FAIL OCR verification events require reason_codes")

    event_details: OcrVerificationEventDetails = {
        "verification_status": verification_status,
        "reason_codes": normalized_reason_codes,
        "required_action_type": (
            required_action_type
            if required_action_type is not None
            else "confirm_fields"
        ),
    }
    if verification_status is VerificationStatus.FAIL and required_action_type is None:
        event_details["required_action_type"] = "upload_missing_file"
    if failure_type is not None:
        event_details["failure_type"] = failure_type
    return event_details


def build_ocr_pipeline_summary(
    job_id: str,
    *,
    task_state: JobState | None = None,
    verification_status: VerificationStatus | None = None,
    required_action_type: OcrRequiredActionType | None = None,
) -> str:
    summary = build_job_summary(job_id, "ocr")
    if task_state is not None:
        summary = f"{summary} task_state:{task_state.value}"
    if verification_status is not None:
        summary = f"{summary} verification_status:{verification_status.value}"
    if required_action_type is not None:
        summary = f"{summary} required_action_type:{required_action_type}"
    return summary


def build_ocr_worker_events(
    *,
    company_ref: str,
    role: str,
    channel: Channel,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    started_task_state: JobState,
    started_verification_status: VerificationStatus,
    verification_task_state: JobState,
    verification_details: OcrVerificationEventDetails,
    completed_task_state: JobState,
    completed_verification_status: VerificationStatus | None = None,
    tool_name: str | None = None,
    occurred_at: str | None = None,
) -> list[WorkerEvent]:
    events = build_worker_events(
        company_ref=company_ref,
        role=role,
        channel=channel,
        job_id=job_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        started_task_state=started_task_state,
        started_verification_status=started_verification_status,
        verification_task_state=verification_task_state,
        verification_status=verification_details["verification_status"],
        completed_task_state=completed_task_state,
        completed_verification_status=(
            completed_verification_status or verification_details["verification_status"]
        ),
        tool_name=tool_name,
        pipeline_name="ocr",
        occurred_at=occurred_at,
        module="ocr",
    )
    verification_event = events[1]
    verification_event["reason_codes"] = list(verification_details["reason_codes"])
    if "required_action_type" in verification_details:
        verification_event["required_action_type"] = verification_details["required_action_type"]
    if "failure_type" in verification_details:
        verification_event["failure_type"] = verification_details["failure_type"]
    return events
