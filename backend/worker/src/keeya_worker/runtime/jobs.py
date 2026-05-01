from datetime import UTC, datetime
from typing import NotRequired, TypedDict, cast
from uuid import uuid4

from keeya_contracts.shared import TelemetryEventContract
from keeya_domain.jobs import JobState
from keeya_domain.shared import Channel, RequiredActionType, VerificationStatus


class WorkerEvent(TypedDict):
    event_id: str
    event_type: str
    occurred_at: str
    company_ref: str
    role: str
    channel: str
    module: str
    job_id: str
    business_ref_type: str
    business_ref_id: str
    task_state: str
    verification_status: str
    tool_name: NotRequired[str]
    pipeline_name: NotRequired[str]
    reason_codes: NotRequired[list[str]]
    required_action_type: NotRequired[RequiredActionType | str]
    failure_type: NotRequired[str]


def build_job_summary(job_id: str, job_type: str, state: JobState = JobState.PENDING) -> str:
    return f"job:{job_id} type:{job_type} state:{state.value}"


def _build_worker_event(
    *,
    event_type: str,
    occurred_at: str,
    company_ref: str,
    role: str,
    channel: Channel,
    module: str,
    job_id: str,
    business_ref_type: str,
    business_ref_id: str,
    task_state: JobState,
    verification_status: VerificationStatus,
    tool_name: str | None,
    pipeline_name: str | None,
) -> WorkerEvent:
    event_contract = TelemetryEventContract(
        event_id=str(uuid4()),
        event_type=event_type,
        occurred_at=occurred_at,
        company_ref=company_ref,
        role=role,
        channel=channel,
        module=module,
        job_id=job_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        tool_name=tool_name,
        task_state=task_state,
        verification_status=verification_status,
    )
    event = cast(WorkerEvent, event_contract.model_dump(mode="json", exclude_none=True))
    if tool_name is not None:
        event["tool_name"] = tool_name
    if pipeline_name is not None:
        event["pipeline_name"] = pipeline_name
    return event


def _resolve_occurred_at(occurred_at: str | None) -> str:
    if occurred_at is not None:
        return occurred_at
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def build_worker_events(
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
    verification_status: VerificationStatus,
    completed_task_state: JobState,
    completed_verification_status: VerificationStatus,
    tool_name: str | None = None,
    pipeline_name: str | None = None,
    occurred_at: str | None = None,
    module: str = "ocr",
) -> list[WorkerEvent]:
    if tool_name is None and pipeline_name is None:
        raise ValueError("tool_name or pipeline_name is required")

    event_occurred_at = _resolve_occurred_at(occurred_at)

    return [
        _build_worker_event(
            event_type="task.started",
            occurred_at=event_occurred_at,
            company_ref=company_ref,
            role=role,
            channel=channel,
            module=module,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            task_state=started_task_state,
            verification_status=started_verification_status,
            tool_name=tool_name,
            pipeline_name=pipeline_name,
        ),
        _build_worker_event(
            event_type="verification.completed",
            occurred_at=event_occurred_at,
            company_ref=company_ref,
            role=role,
            channel=channel,
            module=module,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            task_state=verification_task_state,
            verification_status=verification_status,
            tool_name=tool_name,
            pipeline_name=pipeline_name,
        ),
        _build_worker_event(
            event_type="task.completed",
            occurred_at=event_occurred_at,
            company_ref=company_ref,
            role=role,
            channel=channel,
            module=module,
            job_id=job_id,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            task_state=completed_task_state,
            verification_status=completed_verification_status,
            tool_name=tool_name,
            pipeline_name=pipeline_name,
        ),
    ]
