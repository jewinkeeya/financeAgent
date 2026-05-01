from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TypedDict

from keeya_api.application.classification import (
    run_classification_batch,
    run_reconciliation_matching,
)
from keeya_api.application.classification_task import (
    CheckerResult,
    build_worker_auth_context,
    classification_request_from_job,
    evaluate_classification_checker,
    evaluate_reconciliation_checker,
    reconciliation_request_from_job,
)
from keeya_api.infra.classification_task_store import (
    CLASSIFICATION_JOB_TYPE,
    RECONCILIATION_JOB_TYPE,
    ClassificationTaskJobRecord,
    get_next_queued_classification_task_job,
    mark_classification_task_failed,
    mark_classification_task_running,
    mark_classification_task_succeeded,
)
from keeya_api.infra.telemetry import (
    build_backend_task_lifecycle_events,
    normalize_backend_task_role,
)
from keeya_domain import TaskState, VerificationStatus

logger = logging.getLogger(__name__)


class ClassificationTaskExecutionResult(TypedDict):
    job_id: str
    job_type: str
    task_state: str
    verification_status: str
    reason_code: str | None
    summary: str


def process_queued_classification_job(
    job_id: str | None = None,
) -> ClassificationTaskExecutionResult | None:
    queued_job = get_next_queued_classification_task_job(job_id)
    if queued_job is None:
        return None

    running_claim = mark_classification_task_running(queued_job.job_id)
    if not running_claim.acquired or running_claim.job is None:
        return None
    running_job = running_claim.job

    try:
        checker_result = _execute_business_service_and_checker(running_job)
        updated_job = mark_classification_task_succeeded(
            running_job.job_id,
            verification_status=checker_result.status,
            summary_message=checker_result.summary,
            reason_code=checker_result.reason_code,
            reason_codes=checker_result.reason_codes,
        )
        _log_task_telemetry(
            job=updated_job,
            checker_result=checker_result,
            runtime_failed=False,
        )
        return {
            "job_id": updated_job.job_id,
            "job_type": updated_job.job_type,
            "task_state": updated_job.task_state.value,
            "verification_status": updated_job.verification_status.value,
            "reason_code": checker_result.reason_code,
            "summary": checker_result.summary,
        }
    except Exception as exc:
        # runtime exception 与 Checker FAIL 必须分开收口。这里捕获的是
        # worker 解析请求、调用 service 或运行 checker 的异常，因此写 `task_state=failed`
        # 和 failure_reason，并重新抛出给上层调度器感知；业务执行成功但 checker FAIL
        # 不会进入这个分支。
        failed_job = mark_classification_task_failed(
            running_job.job_id,
            summary_message=f"{running_job.job_type} task failed",
            failure_reason=str(exc),
        )
        _log_task_telemetry(
            job=failed_job,
            checker_result=CheckerResult(
                status=VerificationStatus.FAIL,
                reason_code="runtime_exception",
                summary=str(exc),
                reason_codes=("runtime_exception",),
            ),
            runtime_failed=True,
        )
        raise


def _execute_business_service_and_checker(job: ClassificationTaskJobRecord) -> CheckerResult:
    auth_context = build_worker_auth_context(job)
    if job.job_type == CLASSIFICATION_JOB_TYPE:
        classification_request = classification_request_from_job(job)
        classification_response = run_classification_batch(
            auth_context=auth_context,
            request=classification_request,
        )
        return evaluate_classification_checker(classification_response)
    if job.job_type == RECONCILIATION_JOB_TYPE:
        reconciliation_request = reconciliation_request_from_job(job)
        reconciliation_response = run_reconciliation_matching(
            auth_context=auth_context,
            request=reconciliation_request,
        )
        return evaluate_reconciliation_checker(reconciliation_response)
    raise ValueError(f"unsupported classification worker job_type={job.job_type}")


def _log_task_telemetry(
    *,
    job: ClassificationTaskJobRecord,
    checker_result: CheckerResult,
    runtime_failed: bool,
) -> None:
    occurred_at = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    role = (
        "system"
        if job.source_channel.value == "system"
        else normalize_backend_task_role("finance")
    )
    final_task_state = TaskState.FAILED if runtime_failed else TaskState.SUCCEEDED
    events = build_backend_task_lifecycle_events(
        module="classification",
        company_id=job.company_id,
        role=role,
        channel=job.source_channel.value,
        task_state=final_task_state.value,
        verification_status=checker_result.status.value,
        tool_name=(
            "classify_transactions"
            if job.job_type == CLASSIFICATION_JOB_TYPE
            else "match_invoice"
        ),
        job_id=job.job_id,
        business_ref_type=job.business_ref_type,
        business_ref_id=job.business_ref_id,
        occurred_at=occurred_at,
        job_type=job.job_type,
        completed_extra_fields={
            "reason_code": checker_result.reason_code,
            "runtime_failed": runtime_failed,
        },
    )
    # PRD15 要求 worker 使用持久化 job_id 补齐任务生命周期埋点。
    # 既有同步 service 可能仍会发自己的随机 job telemetry；这里追加的是异步任务
    # 维度的 canonical 事件，供任务、audit、benchmark 之间稳定关联。
    for event in events:
        logger.info("classification_async_telemetry %s", event)
    logger.info(
        "classification_async_telemetry %s",
        {
            "event_type": "verification.completed",
            "occurred_at": occurred_at,
            "module": "classification",
            "company_ref": job.company_id,
            "role": role,
            "channel": job.source_channel.value,
            "job_id": job.job_id,
            "job_type": job.job_type,
            "business_ref_type": job.business_ref_type,
            "business_ref_id": job.business_ref_id,
            "task_state": final_task_state.value,
            "verification_status": checker_result.status.value,
            "reason_codes": list(checker_result.reason_codes),
        },
    )
