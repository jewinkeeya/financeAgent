from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TypedDict

from keeya_api.application.report_generation_task import (
    build_report_generation_worker_auth_context,
    report_generation_request_from_job,
    report_generation_source_version_from_job,
)
from keeya_api.application.reporting import (
    _generate_report_artifact_core as generate_report_artifact,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.report_checker import (
    ReportGenerationCheckerResult,
    ReportGenerationCheckInput,
    evaluate_report_generation_checker,
)
from keeya_api.infra.report_task_store import (
    REPORT_GENERATION_TIMEOUT_SECONDS,
    ReportGenerationTaskJobRecord,
    get_next_queued_report_generation_task_job,
    mark_report_generation_item_running,
    mark_report_generation_item_succeeded,
    mark_report_generation_task_failed,
    mark_report_generation_task_running,
    mark_report_generation_task_succeeded,
    mark_report_generation_task_timeout_failed,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ReportGenerateRequestContract, ReportGenerateResponseContract
from keeya_domain import TaskState, VerificationStatus

logger = logging.getLogger(__name__)

ReportGenerationCallable = Callable[
    [AuthContext, ReportGenerateRequestContract],
    ReportGenerateResponseContract,
]


class ReportGenerationExecutionResult(TypedDict):
    job_id: str
    task_state: str
    verification_status: str
    reason_code: str | None
    summary: str


def process_queued_report_generation_job(
    job_id: str | None = None,
    *,
    generate: ReportGenerationCallable | None = None,
) -> ReportGenerationExecutionResult | None:
    queued_job = get_next_queued_report_generation_task_job(job_id)
    if queued_job is None:
        return None

    started_at = _utc_now()
    running_claim = mark_report_generation_task_running(queued_job.job_id, now=started_at)
    if not running_claim.acquired or running_claim.job is None:
        return None
    running_job = running_claim.job
    deadline_at = started_at + timedelta(seconds=REPORT_GENERATION_TIMEOUT_SECONDS)

    try:
        request, auth_context = _run_prepare_input(
            job=running_job,
            deadline_at=deadline_at,
        )
        response = _run_generate_report(
            job=running_job,
            auth_context=auth_context,
            request=request,
            deadline_at=deadline_at,
            generate=generate or _default_generate_report,
        )
        checker_result = _run_checker(
            job=running_job,
            request=request,
            response=response,
            deadline_at=deadline_at,
        )
        _run_persist_result(job=running_job, deadline_at=deadline_at)
        final_job = _run_publish_notification(
            job=running_job,
            checker_result=checker_result,
            artifact_id=_first_artifact_id(response),
            deadline_at=deadline_at,
        )
        _log_task_telemetry(
            job=final_job,
            checker_result=checker_result,
            runtime_failed=False,
        )
        return {
            "job_id": final_job.job_id,
            "task_state": final_job.task_state.value,
            "verification_status": final_job.verification_status.value,
            "reason_code": checker_result.reason_code,
            "summary": checker_result.summary,
        }
    except _ReportGenerationTimeout as timeout:
        failed_job = mark_report_generation_task_timeout_failed(
            running_job.job_id,
            item_key=timeout.item_key,
            now=timeout.observed_at,
        )
        _log_task_telemetry(job=failed_job, checker_result=None, runtime_failed=True)
        return {
            "job_id": failed_job.job_id,
            "task_state": failed_job.task_state.value,
            "verification_status": failed_job.verification_status.value,
            "reason_code": failed_job.timeout_reason,
            "summary": failed_job.latest_message or "report generation timed out",
        }
    except Exception as exc:
        # runtime exception 表示请求反解析、报表生成调用或 checker 执行链路
        # 没有完成，因此只能写 task_state=failed，不能伪造 job_check_results 或
        # verification.completed。checker 自身返回 FAIL 的业务不可交付路径不会进入这里。
        failed_job = mark_report_generation_task_failed(
            running_job.job_id,
            summary_message="report generation failed",
            failure_reason=str(exc),
        )
        _log_task_telemetry(job=failed_job, checker_result=None, runtime_failed=True)
        raise


def _run_prepare_input(
    *,
    job: ReportGenerationTaskJobRecord,
    deadline_at: datetime,
) -> tuple[ReportGenerateRequestContract, AuthContext]:
    _raise_if_timed_out(job.job_id, "prepare_input", deadline_at)
    mark_report_generation_item_running(job.job_id, "prepare_input", now=_utc_now())
    request = report_generation_request_from_job(job)
    auth_context = build_report_generation_worker_auth_context(job)
    _raise_if_timed_out(job.job_id, "prepare_input", deadline_at)
    mark_report_generation_item_succeeded(job.job_id, "prepare_input", now=_utc_now())
    return request, auth_context


def _run_generate_report(
    *,
    job: ReportGenerationTaskJobRecord,
    auth_context: AuthContext,
    request: ReportGenerateRequestContract,
    deadline_at: datetime,
    generate: ReportGenerationCallable,
) -> ReportGenerateResponseContract:
    _raise_if_timed_out(job.job_id, "generate_report", deadline_at)
    mark_report_generation_item_running(job.job_id, "generate_report", now=_utc_now())
    response = generate(auth_context, request)
    _prepare_report_exports_for_checker(
        job=job,
        auth_context=auth_context,
        response=response,
        deadline_at=deadline_at,
    )
    _raise_if_timed_out(job.job_id, "generate_report", deadline_at)
    mark_report_generation_item_succeeded(job.job_id, "generate_report", now=_utc_now())
    return response


def _run_checker(
    *,
    job: ReportGenerationTaskJobRecord,
    request: ReportGenerateRequestContract,
    response: ReportGenerateResponseContract,
    deadline_at: datetime,
) -> ReportGenerationCheckerResult:
    _raise_if_timed_out(job.job_id, "run_checker", deadline_at)
    mark_report_generation_item_running(job.job_id, "run_checker", now=_utc_now())
    with get_engine().begin() as connection:
        checker_result = evaluate_report_generation_checker(
            connection,
            ReportGenerationCheckInput(
                company_id=job.company_id,
                report_type=_first_artifact_report_type(response, request),
                period_from=str(request.period_from),
                period_to=str(request.period_to),
                expected_source_version=report_generation_source_version_from_job(job),
                artifact_id=_first_artifact_id(response),
            ),
        )
    _raise_if_timed_out(job.job_id, "run_checker", deadline_at)
    mark_report_generation_item_succeeded(job.job_id, "run_checker", now=_utc_now())
    return checker_result


def _run_persist_result(
    *,
    job: ReportGenerationTaskJobRecord,
    deadline_at: datetime,
) -> None:
    _raise_if_timed_out(job.job_id, "persist_result", deadline_at)
    mark_report_generation_item_running(job.job_id, "persist_result", now=_utc_now())
    # 当前 schema 没有 jobs.result_ref_type/result_ref_id，persist_result
    # 任务项只承担“结果已准备好被 checker result/details 收敛”的边界，不写不存在列。
    _raise_if_timed_out(job.job_id, "persist_result", deadline_at)
    mark_report_generation_item_succeeded(job.job_id, "persist_result", now=_utc_now())


def _run_publish_notification(
    *,
    job: ReportGenerationTaskJobRecord,
    checker_result: ReportGenerationCheckerResult,
    artifact_id: str | None,
    deadline_at: datetime,
) -> ReportGenerationTaskJobRecord:
    _raise_if_timed_out(job.job_id, "publish_notification", deadline_at)
    mark_report_generation_item_running(job.job_id, "publish_notification", now=_utc_now())
    final_job = mark_report_generation_task_succeeded(
        job.job_id,
        checker_result=checker_result,
        artifact_id=artifact_id,
        now=_utc_now(),
    )
    mark_report_generation_item_succeeded(job.job_id, "publish_notification", now=_utc_now())
    return final_job


def _default_generate_report(
    auth_context: AuthContext,
    request: ReportGenerateRequestContract,
) -> ReportGenerateResponseContract:
    # worker 默认调用既有 application core，而不是 public
    # `generate_report_artifact()`，是为了避免 public 入口再次创建内部 envelope 并发出
    # 随机 job_id telemetry。测试和后续调度器仍可通过 `generate=` 注入替代实现。
    # 异步 report_generation 任务的目标是产出可追溯正式结果，并进入 checker。
    # 因此这里强制 `finalize=True`，避免任务跑在“仅预览不落库”模式导致 checker 误判
    # artifact_missing。
    finalized_request = request.model_copy(update={"finalize": True})
    return generate_report_artifact(auth_context=auth_context, request=finalized_request)


def _raise_if_timed_out(job_id: str, item_key: str, deadline_at: datetime) -> None:
    observed_at = _utc_now()
    if observed_at > deadline_at:
        raise _ReportGenerationTimeout(job_id=job_id, item_key=item_key, observed_at=observed_at)


def _first_artifact_id(response: ReportGenerateResponseContract) -> str | None:
    if not response.artifacts:
        return None
    return response.artifacts[0].id


def _first_artifact_report_type(
    response: ReportGenerateResponseContract,
    request: ReportGenerateRequestContract,
) -> str:
    # `report_type=all` 会在报表核心里拆成 pnl/bilan/cash_flow 三个正式 artifact。
    # checker 当前以单个 artifact 为锚点验证 source_version 和导出文件，因此这里必须用
    # artifact 自身类型，而不能继续传 request.report_type=all 导致 DB 查询不到行。
    if not response.artifacts:
        return request.report_type
    return response.artifacts[0].report_type


def _prepare_report_exports_for_checker(
    *,
    job: ReportGenerationTaskJobRecord,
    auth_context: AuthContext,
    response: ReportGenerateResponseContract,
    deadline_at: datetime,
) -> None:
    """在 report checker 前准备正式导出文件。

    报表生成的 PRD 要求 artifact 与可导出文件一起形成闭环。这里仍复用
    `export_prepare` 的正式 job/checker/文件存储链路，避免 report_generation worker
    直接双写 `export_files` 或绕过下载完整性校验。
    """

    finalized_artifacts = [artifact for artifact in response.artifacts if artifact.is_finalized]
    if not finalized_artifacts:
        return
    from keeya_api.application.export_prepare import prepare_report_export
    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    for artifact in finalized_artifacts:
        _raise_if_timed_out(job.job_id, "generate_report", deadline_at)
        for export in artifact.exports:
            export_format = export.export_format
            if not export_format:
                continue
            accepted = prepare_report_export(
                auth_context=auth_context,
                artifact_id=artifact.id,
                export_format=export_format,
            )
            if accepted.export_file is not None:
                continue
            if accepted.job_id is None:
                raise RuntimeError("report_export_prepare_job_missing")
            export_result = process_queued_export_prepare_job(accepted.job_id)
            if export_result is None or export_result["task_state"] != TaskState.SUCCEEDED.value:
                raise RuntimeError("report_export_prepare_not_completed")


def _log_task_telemetry(
    *,
    job: ReportGenerationTaskJobRecord,
    checker_result: ReportGenerationCheckerResult | None,
    runtime_failed: bool,
) -> None:
    occurred_at = _utc_now().isoformat(timespec="seconds").replace("+00:00", "Z")
    verification_status = (
        VerificationStatus.FAIL
        if checker_result is None
        else VerificationStatus(checker_result.status)
    )
    terminal_state = TaskState.FAILED if runtime_failed else TaskState.SUCCEEDED
    events: list[dict[str, object]] = [
        _telemetry_event(
            event_type="task.created",
            occurred_at=occurred_at,
            job=job,
            task_state=TaskState.QUEUED,
            verification_status=VerificationStatus.PENDING,
        ),
        _telemetry_event(
            event_type="task.state_changed",
            occurred_at=occurred_at,
            job=job,
            task_state=TaskState.RUNNING,
            verification_status=VerificationStatus.PENDING,
        ),
    ]
    if checker_result is not None:
        events.append(
            _telemetry_event(
                event_type="verification.completed",
                occurred_at=occurred_at,
                job=job,
                task_state=TaskState.RUNNING,
                verification_status=verification_status,
                reason_codes=list(checker_result.reason_codes),
            )
        )
    events.append(
        _telemetry_event(
            event_type="task.state_changed",
            occurred_at=occurred_at,
            job=job,
            task_state=terminal_state,
            verification_status=verification_status,
            failure_type="runtime_failed" if runtime_failed else None,
        )
    )
    for event in events:
        logger.info("report_generation_async_telemetry %s", event)


def _telemetry_event(
    *,
    event_type: str,
    occurred_at: str,
    job: ReportGenerationTaskJobRecord,
    task_state: TaskState,
    verification_status: VerificationStatus,
    reason_codes: list[str] | None = None,
    failure_type: str | None = None,
) -> dict[str, object]:
    event: dict[str, object] = {
        "event_type": event_type,
        "occurred_at": occurred_at,
        "module": "report_generation",
        "company_ref": job.company_id,
        "role": "system" if job.source_channel.value == "system" else "finance",
        "channel": job.source_channel.value,
        "job_id": job.job_id,
        "job_type": job.job_type,
        "business_ref_type": job.business_ref_type,
        "business_ref_id": job.business_ref_id,
        "task_state": task_state.value,
        "verification_status": verification_status.value,
        "tool_name": "generate_report",
    }
    if reason_codes is not None:
        event["reason_codes"] = reason_codes
    if failure_type is not None:
        event["failure_type"] = failure_type
    return event


def _utc_now() -> datetime:
    return datetime.now(UTC)


class _ReportGenerationTimeout(Exception):
    def __init__(self, *, job_id: str, item_key: str, observed_at: datetime) -> None:
        super().__init__(f"report_generation timeout for {job_id}:{item_key}")
        self.job_id = job_id
        self.item_key = item_key
        self.observed_at = observed_at
