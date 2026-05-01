from __future__ import annotations

import signal
import threading
from collections.abc import Callable
from typing import TypedDict

from keeya_api.application.analysis_query import (
    AnalysisQueryRequest,
    AnalysisQueryResponse,
    AnalysisQueryService,
    analysis_query_request_from_replay_payload,
    build_analysis_query_worker_auth_context,
    evaluate_analysis_query_checker,
)
from keeya_api.infra.analysis_query_task_store import (
    ANALYSIS_QUERY_TIMEOUT_SECONDS,
    AnalysisQueryPayloadError,
    AnalysisQueryTaskJobRecord,
    get_next_queued_analysis_query_task_job,
    load_analysis_query_replay_payload,
    mark_analysis_query_task_failed,
    mark_analysis_query_task_running,
    mark_analysis_query_task_succeeded,
)
from keeya_contracts.auth import AuthContext

AnalysisQueryExecutor = Callable[[AnalysisQueryRequest, AuthContext], AnalysisQueryResponse]


class AnalysisQueryExecutionResult(TypedDict):
    job_id: str
    task_state: str
    verification_status: str
    reason_code: str | None
    summary: str


class _AnalysisQueryTimeout(BaseException):
    pass


def process_queued_analysis_query_job(
    job_id: str | None = None,
    *,
    execute: AnalysisQueryExecutor | None = None,
    timeout_seconds: float = ANALYSIS_QUERY_TIMEOUT_SECONDS,
) -> AnalysisQueryExecutionResult | None:
    queued_job = get_next_queued_analysis_query_task_job(job_id)
    if queued_job is None:
        return None

    running_claim = mark_analysis_query_task_running(queued_job.job_id)
    if not running_claim.acquired or running_claim.job is None:
        return None
    running_job = running_claim.job

    try:
        payload = load_analysis_query_replay_payload(running_job)
        request = analysis_query_request_from_replay_payload(payload)
        auth_context = build_analysis_query_worker_auth_context(running_job)
        response = _execute_with_signal_timeout(
            execute or _default_execute,
            request,
            auth_context,
            timeout_seconds=timeout_seconds,
        )
        if response.status == "error" or response.execution_status == "failed":
            failure_reason = response.error_category or "analysis_query_execution_failed"
            failed_job = mark_analysis_query_task_failed(
                running_job.job_id,
                summary_message="analysis query execution failed",
                failure_reason=failure_reason,
            )
            return _failed_result(failed_job, failure_reason)
        checker_result = evaluate_analysis_query_checker(response)
        final_job = mark_analysis_query_task_succeeded(
            running_job.job_id,
            checker_result=checker_result,
        )
        return {
            "job_id": final_job.job_id,
            "task_state": final_job.task_state.value,
            "verification_status": final_job.verification_status.value,
            "reason_code": checker_result.reason_code,
            "summary": checker_result.summary,
        }
    except _AnalysisQueryTimeout:
        failed_job = mark_analysis_query_task_failed(
            running_job.job_id,
            summary_message="analysis query timed out",
            failure_reason="analysis_query_timeout",
            timeout_reason="analysis_query_timeout",
        )
        return {
            "job_id": failed_job.job_id,
            "task_state": failed_job.task_state.value,
            "verification_status": failed_job.verification_status.value,
            "reason_code": failed_job.timeout_reason,
            "summary": failed_job.latest_message or "analysis query timed out",
        }
    except AnalysisQueryPayloadError:
        failed_job = mark_analysis_query_task_failed(
            running_job.job_id,
            summary_message="analysis query payload invalid",
            failure_reason="analysis_query_payload_invalid",
        )
        return _failed_result(failed_job, "analysis_query_payload_invalid")
    except ValueError as exc:
        if str(exc) != "analysis_query_unsupported_source_channel":
            raise
        failed_job = mark_analysis_query_task_failed(
            running_job.job_id,
            summary_message="analysis query unsupported source channel",
            failure_reason="analysis_query_unsupported_source_channel",
        )
        return _failed_result(failed_job, "analysis_query_unsupported_source_channel")
    except RuntimeError as exc:
        if str(exc) == "analysis_query_timeout_unavailable":
            failed_job = mark_analysis_query_task_failed(
                running_job.job_id,
                summary_message="analysis query timeout unavailable",
                failure_reason="analysis_query_timeout_unavailable",
            )
            return _failed_result(failed_job, "analysis_query_timeout_unavailable")
        mark_analysis_query_task_failed(
            running_job.job_id,
            summary_message="analysis query failed",
            failure_reason=str(exc),
        )
        raise
    except Exception as exc:
        # 运行时异常说明 request 重放、鉴权构造或服务调用没有完整进入
        # deterministic Checker，因此只能写 failed，不写 job_check_results。
        mark_analysis_query_task_failed(
            running_job.job_id,
            summary_message="analysis query failed",
            failure_reason=str(exc),
        )
        raise


def _default_execute(
    request: AnalysisQueryRequest,
    auth_context: AuthContext,
) -> AnalysisQueryResponse:
    return AnalysisQueryService().execute(request, auth_context=auth_context)


def _execute_with_signal_timeout(
    execute: AnalysisQueryExecutor,
    request: AnalysisQueryRequest,
    auth_context: AuthContext,
    *,
    timeout_seconds: float,
) -> AnalysisQueryResponse:
    _assert_signal_timeout_available()
    previous_handler = signal.getsignal(signal.SIGALRM)
    previous_timer = signal.getitimer(signal.ITIMER_REAL)

    def _raise_timeout(_signum: int, _frame: object) -> None:
        raise _AnalysisQueryTimeout("analysis query timed out")

    # 这里不用后台线程，因为线程超时不能阻止 service 继续写
    # analysis_query_logs。SIGALRM 抛 BaseException，故不会被 service 内部
    # `except Exception` 吃掉，超时后不会继续提交查询日志。
    signal.signal(signal.SIGALRM, _raise_timeout)
    signal.setitimer(signal.ITIMER_REAL, timeout_seconds)
    try:
        return execute(request, auth_context)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, previous_handler)
        if previous_timer[0] > 0:
            signal.setitimer(signal.ITIMER_REAL, previous_timer[0], previous_timer[1])


def _assert_signal_timeout_available() -> None:
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("analysis_query_timeout_unavailable")
    if not hasattr(signal, "setitimer") or not hasattr(signal, "SIGALRM"):
        raise RuntimeError("analysis_query_timeout_unavailable")


def _failed_result(
    failed_job: AnalysisQueryTaskJobRecord,
    reason_code: str,
) -> AnalysisQueryExecutionResult:
    # 失败路径统一从持久化 job 回读状态，避免返回值和数据库终态分叉。
    return {
        "job_id": failed_job.job_id,
        "task_state": failed_job.task_state.value,
        "verification_status": failed_job.verification_status.value,
        "reason_code": reason_code,
        "summary": failed_job.latest_message or reason_code,
    }
