from keeya_domain.jobs import JobState
from keeya_domain.shared import Channel, VerificationStatus
from keeya_worker.runtime.jobs import WorkerEvent, build_job_summary, build_worker_events


def build_ingestion_pipeline_summary(job_id: str) -> str:
    return build_job_summary(job_id, "ingestion")


def build_ingestion_worker_events(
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
    occurred_at: str | None = None,
) -> list[WorkerEvent]:
    return build_worker_events(
        company_ref=company_ref,
        role=role,
        channel=channel,
        job_id=job_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        started_task_state=started_task_state,
        started_verification_status=started_verification_status,
        verification_task_state=verification_task_state,
        verification_status=verification_status,
        completed_task_state=completed_task_state,
        completed_verification_status=completed_verification_status,
        tool_name=tool_name,
        pipeline_name="ingestion",
        occurred_at=occurred_at,
        module="ocr",
    )
