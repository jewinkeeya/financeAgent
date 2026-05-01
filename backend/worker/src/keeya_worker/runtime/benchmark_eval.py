from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict, cast

from keeya_api.application.benchmark_comparison import (
    compare_with_baseline,
    render_benchmark_comparison_summary,
)
from keeya_api.application.benchmark_eval import (
    BENCHMARK_EVAL_BUSINESS_REF_TYPE,
    BENCHMARK_EVAL_JOB_TYPE,
    BenchmarkEvalJobRecord,
    get_next_queued_benchmark_eval_job,
    mark_benchmark_eval_job_failed,
    mark_benchmark_eval_job_running,
    mark_benchmark_eval_job_succeeded,
    resolve_benchmark_eval_job_output_dir,
)
from keeya_api.infra.telemetry import build_backend_task_lifecycle_events
from keeya_domain import Channel, SourceChannel, TaskState, VerificationStatus
from keeya_worker.runtime.benchmark import (
    resolve_benchmark_fixture_dir,
    run_benchmark_suite,
)
from keeya_worker.runtime.jobs import build_worker_events

logger = logging.getLogger(__name__)
_SUITE_FIXTURE_ENV_BY_NAME = {
    "ocr_offline": "KEEYA_BENCHMARK_OCR_OFFLINE_FIXTURE_DIR",
    "ocr_prompt": "KEEYA_BENCHMARK_OCR_PROMPT_FIXTURE_DIR",
    "non_ocr_prompt": "KEEYA_BENCHMARK_NON_OCR_PROMPT_FIXTURE_DIR",
}


class BenchmarkFailedSampleExecution(TypedDict):
    suite: str
    sample_id: str
    prompt_id: str | None
    case_kind: str | None
    failure_reason: str | None
    mismatches: list[str]
    failed_suites: list[str]
    reason_code: str | None


class BenchmarkSuiteExecution(TypedDict):
    suite: str
    exit_code: int
    status: str
    total_samples: int | None
    failed_samples: int | None
    token_in: int | None
    token_out: int | None
    latency_ms: int | None
    summary_path: str | None
    text_report_path: str | None
    failure_reason: str | None
    failed_sample_details: list[BenchmarkFailedSampleExecution]


class BenchmarkEvalExecutionResult(TypedDict):
    job_id: str
    task_state: str
    verification_status: str
    reason_code: str | None
    json_summary_path: str
    text_report_path: str
    suite_results: list[BenchmarkSuiteExecution]


def process_queued_benchmark_eval_job(
    job_id: str | None = None,
) -> BenchmarkEvalExecutionResult | None:
    queued_job = get_next_queued_benchmark_eval_job(job_id)
    if queued_job is None:
        return None

    running_job = mark_benchmark_eval_job_running(queued_job.job_id)
    aggregate_summary_path, aggregate_report_path = _aggregate_artifact_paths(running_job.job_id)
    try:
        suite_results = [
            _run_suite_for_job(running_job, suite_name)
            for suite_name in running_job.suites
        ]
        final_task_state, reason_code = _resolve_final_state(suite_results)
        verification_status = (
            VerificationStatus.PASS
            if final_task_state is TaskState.SUCCEEDED
            else VerificationStatus.FAIL
        )
        aggregate_report = _build_aggregate_report(
            job=running_job,
            suite_results=suite_results,
            task_state=final_task_state,
            verification_status=verification_status,
            reason_code=reason_code,
            json_summary_path=aggregate_summary_path,
            text_report_path=aggregate_report_path,
        )
        _attach_baseline_comparison(
            job=running_job,
            aggregate_report=aggregate_report,
        )
        generated_at = str(aggregate_report["generated_at"])
        _write_aggregate_artifacts(
            aggregate_report=aggregate_report,
            summary_path=aggregate_summary_path,
            text_report_path=aggregate_report_path,
        )

        if final_task_state is TaskState.SUCCEEDED:
            updated_job = mark_benchmark_eval_job_succeeded(
                running_job.job_id,
                summary_message="benchmark eval completed",
            )
        else:
            updated_job = mark_benchmark_eval_job_failed(
                running_job.job_id,
                summary_message=_failed_summary_message(reason_code),
                failure_reason=_failed_reason_text(reason_code, suite_results),
            )

        _log_benchmark_worker_events(
            job=updated_job,
            suite_results=suite_results,
            reason_code=reason_code,
            occurred_at=generated_at,
        )
        _log_benchmark_task_telemetry(
            job=updated_job,
            suite_results=suite_results,
            reason_code=reason_code,
            occurred_at=generated_at,
            json_summary_path=aggregate_summary_path,
            text_report_path=aggregate_report_path,
        )
        return {
            "job_id": updated_job.job_id,
            "task_state": updated_job.task_state.value,
            "verification_status": updated_job.verification_status.value,
            "reason_code": reason_code,
            "json_summary_path": str(aggregate_summary_path),
            "text_report_path": str(aggregate_report_path),
            "suite_results": suite_results,
        }
    except Exception as exc:
        failed_job = mark_benchmark_eval_job_failed(
            running_job.job_id,
            summary_message="benchmark eval failed before artifacts were persisted",
            failure_reason=str(exc),
        )
        occurred_at = _utc_now_isoformat()
        _log_benchmark_worker_events(
            job=failed_job,
            suite_results=[],
            reason_code="runtime_exception",
            occurred_at=occurred_at,
        )
        _log_benchmark_task_telemetry(
            job=failed_job,
            suite_results=[],
            reason_code="runtime_exception",
            occurred_at=occurred_at,
            json_summary_path=aggregate_summary_path,
            text_report_path=aggregate_report_path,
        )
        raise


def _run_suite_for_job(
    job: BenchmarkEvalJobRecord,
    suite_name: str,
) -> BenchmarkSuiteExecution:
    output_dir = resolve_benchmark_eval_job_output_dir(job.job_id) / suite_name
    fixture_dir = _resolve_fixture_dir(suite_name)
    try:
        result = run_benchmark_suite(
            suite_name,
            fixture_dir=fixture_dir,
            output_dir=output_dir,
        )
    except ValueError as exc:
        # fixture 缺失/非法属于“输入配置错误”，不是业务 regression；
        # worker 不能让这类异常把 job 留在 running，而是要把它收敛成失败证据写进聚合报告。
        return {
            "suite": suite_name,
            "exit_code": 2,
            "status": "input_invalid",
            "total_samples": None,
            "failed_samples": None,
            "token_in": None,
            "token_out": None,
            "latency_ms": None,
            "summary_path": None,
            "text_report_path": None,
            "failure_reason": str(exc),
            "failed_sample_details": [],
        }
    except Exception as exc:  # noqa: BLE001 - benchmark runtime must surface concrete failure type
        return {
            "suite": suite_name,
            "exit_code": 3,
            "status": "runtime_exception",
            "total_samples": None,
            "failed_samples": None,
            "token_in": None,
            "token_out": None,
            "latency_ms": None,
            "summary_path": None,
            "text_report_path": None,
            "failure_reason": f"{type(exc).__name__}: {exc}",
            "failed_sample_details": [],
        }

    report = result.get("report")
    total_samples = _optional_int_report_field(report, "total_samples")
    failed_samples = _optional_int_report_field(report, "failed_samples")
    exit_code = _required_int_mapping_field(result, "exit_code")
    usage_totals = _benchmark_usage_totals(result)
    return {
        "suite": suite_name,
        "exit_code": exit_code,
        "status": "ok" if exit_code == 0 else "regression",
        "total_samples": total_samples,
        "failed_samples": failed_samples,
        "token_in": usage_totals["token_in"],
        "token_out": usage_totals["token_out"],
        "latency_ms": usage_totals["latency_ms"],
        "summary_path": str(result["summary_path"]),
        "text_report_path": str(result["text_report_path"]),
        "failure_reason": (
            None
            if exit_code == 0
            else f"benchmark regression detected for suite={suite_name}"
        ),
        "failed_sample_details": _extract_failed_sample_details(suite_name, report),
    }


def _build_aggregate_report(
    *,
    job: BenchmarkEvalJobRecord,
    suite_results: list[BenchmarkSuiteExecution],
    task_state: TaskState,
    verification_status: VerificationStatus,
    reason_code: str | None,
    json_summary_path: Path,
    text_report_path: Path,
) -> dict[str, object]:
    failed_suites = [suite["suite"] for suite in suite_results if suite["exit_code"] != 0]
    failed_samples = _build_aggregate_failed_samples(
        suite_results=suite_results,
        reason_code=reason_code,
    )
    return {
        "suite": BENCHMARK_EVAL_JOB_TYPE,
        "job_id": job.job_id,
        "requested_suites": list(job.suites),
        "generated_at": _utc_now_isoformat(),
        "task_state": task_state.value,
        "verification_status": verification_status.value,
        "reason_code": reason_code,
        "json_summary_path": str(json_summary_path),
        "text_report_path": str(text_report_path),
        "failed_suites": failed_suites,
        "failed_samples": failed_samples,
        "suite_results": suite_results,
    }


def _write_aggregate_artifacts(
    *,
    aggregate_report: dict[str, object],
    summary_path: Path,
    text_report_path: Path,
) -> None:
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(
        json.dumps(aggregate_report, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    text_report_path.write_text(
        _render_aggregate_report(aggregate_report) + "\n",
        encoding="utf-8",
    )


def _resolve_final_state(
    suite_results: list[BenchmarkSuiteExecution],
) -> tuple[TaskState, str | None]:
    if all(suite["exit_code"] == 0 for suite in suite_results):
        return TaskState.SUCCEEDED, None
    if any(suite["exit_code"] == 1 for suite in suite_results):
        return TaskState.FAILED, "regression_detected"
    if any(suite["exit_code"] == 2 for suite in suite_results):
        return TaskState.FAILED, "invalid_fixture_input"
    return TaskState.FAILED, "runtime_exception"


def _render_aggregate_report(aggregate_report: dict[str, object]) -> str:
    suite_results = cast(list[BenchmarkSuiteExecution], aggregate_report["suite_results"])
    requested_suites = cast(list[str], aggregate_report["requested_suites"])
    failed_suites = cast(list[str], aggregate_report["failed_suites"])
    lines = [
        (
            f"suite={aggregate_report['suite']} job_id={aggregate_report['job_id']} "
            f"task_state={aggregate_report['task_state']} "
            f"verification_status={aggregate_report['verification_status']}"
        ),
        "requested_suites=" + "|".join(requested_suites),
        "failed_suites=" + ("|".join(failed_suites) if failed_suites else "-"),
        "failed_sample_ids="
        + _format_aggregate_failed_sample_ids(aggregate_report["failed_samples"]),
        "reason_code="
        + (
            str(aggregate_report["reason_code"])
            if aggregate_report["reason_code"]
            else "-"
        ),
        "json_summary_path=" + str(aggregate_report["json_summary_path"]),
        "text_report_path=" + str(aggregate_report["text_report_path"]),
    ]
    for suite in suite_results:
        assert isinstance(suite, dict)
        lines.append(
            " ".join(
                (
                    f"suite_name={suite['suite']}",
                    f"exit_code={suite['exit_code']}",
                    f"status={suite['status']}",
                    "total_samples="
                    + (
                        str(suite["total_samples"])
                        if suite["total_samples"] is not None
                        else "-"
                    ),
                    "failed_samples="
                    + (
                        str(suite["failed_samples"])
                        if suite["failed_samples"] is not None
                        else "-"
                    ),
                    "token_in="
                    + (
                        str(suite.get("token_in"))
                        if suite.get("token_in") is not None
                        else "-"
                    ),
                    "token_out="
                    + (
                        str(suite.get("token_out"))
                        if suite.get("token_out") is not None
                        else "-"
                    ),
                    "latency_ms="
                    + (
                        str(suite.get("latency_ms"))
                        if suite.get("latency_ms") is not None
                        else "-"
                    ),
                    "summary_path=" + (suite["summary_path"] or "-"),
                    "text_report_path=" + (suite["text_report_path"] or "-"),
                    "failure_reason=" + (suite["failure_reason"] or "-"),
                )
            )
        )
    failed_samples = cast(
        list[BenchmarkFailedSampleExecution],
        aggregate_report["failed_samples"],
    )
    for failed_sample in failed_samples:
        # aggregate 文本报告直接展开失败样本关键字段，
        # 让发布脚本和 reviewer 不必再跳转 suite JSON，就能定位 prompt 层退化样本。
        lines.append(
            " ".join(
                (
                    f"sample_id={failed_sample['sample_id']}",
                    f"prompt_id={failed_sample['prompt_id'] or '-'}",
                    "failed_suites=" + "|".join(failed_sample["failed_suites"]),
                    "reason_code=" + (failed_sample["reason_code"] or "-"),
                    f"suite={failed_sample['suite']}",
                    "case_kind=" + (failed_sample["case_kind"] or "-"),
                    "failure_reason=" + (failed_sample["failure_reason"] or "-"),
                    "mismatches="
                    + (
                        "|".join(failed_sample["mismatches"])
                        if failed_sample["mismatches"]
                        else "-"
                    ),
                )
            )
        )
    baseline_comparison = aggregate_report.get("baseline_comparison")
    if isinstance(baseline_comparison, Mapping):
        # 文本报告只追加 comparison 的人类摘要，不在 worker 里重算任何
        # 发布门禁；具体规则仍由 application comparison 服务统一维护。
        lines.append(render_benchmark_comparison_summary(baseline_comparison))
    return "\n".join(lines)


def _extract_failed_sample_details(
    suite_name: str,
    report: object,
) -> list[BenchmarkFailedSampleExecution]:
    if not isinstance(report, Mapping):
        return []
    samples = report.get("samples")
    if not isinstance(samples, list):
        return []

    # 不同 suite 的 sample schema 不完全一致；这里只抽取公共且存在的字段。
    # OCR offline 可能没有 prompt_id，非 OCR prompt 必须有 prompt_id，缺失时保留 None
    # 而不是让聚合报告因为某个旧 suite 的结构差异失败。
    failed_samples: list[BenchmarkFailedSampleExecution] = []
    for sample in samples:
        if not isinstance(sample, Mapping) or sample.get("passed") is not False:
            continue
        sample_id = _optional_string(sample.get("sample_id"))
        if sample_id is None:
            continue
        failed_samples.append(
            {
                "suite": suite_name,
                "sample_id": sample_id,
                "prompt_id": _optional_string(sample.get("prompt_id")),
                "case_kind": _optional_string(sample.get("case_kind")),
                "failure_reason": _optional_string(sample.get("failure_reason")),
                "mismatches": _string_list(sample.get("mismatches")),
                "failed_suites": [suite_name],
                "reason_code": None,
            }
        )
    return failed_samples


def _optional_int_report_field(report: object, field_name: str) -> int | None:
    if not isinstance(report, Mapping):
        return None
    value = report.get(field_name)
    if value is None:
        return None
    if isinstance(value, int):
        return value
    raise ValueError(f"benchmark report field {field_name} must be an integer")


def _required_int_mapping_field(payload: Mapping[str, object], field_name: str) -> int:
    value = payload.get(field_name)
    if isinstance(value, int):
        return value
    raise ValueError(f"benchmark runner result field {field_name} must be an integer")


def _build_aggregate_failed_samples(
    *,
    suite_results: list[BenchmarkSuiteExecution],
    reason_code: str | None,
) -> list[BenchmarkFailedSampleExecution]:
    failed_samples: list[BenchmarkFailedSampleExecution] = []
    for suite in suite_results:
        if suite["exit_code"] == 0:
            continue
        for sample in suite["failed_sample_details"]:
            failed_samples.append(
                {
                    "suite": sample["suite"],
                    "sample_id": sample["sample_id"],
                    "prompt_id": sample["prompt_id"],
                    "case_kind": sample["case_kind"],
                    "failure_reason": sample["failure_reason"],
                    "mismatches": list(sample["mismatches"]),
                    "failed_suites": [suite["suite"]],
                    "reason_code": reason_code,
                }
            )
    return failed_samples


def _benchmark_usage_totals(result: Mapping[str, object]) -> dict[str, int | None]:
    # token/latency 来自 runner 返回的 telemetry-like runs，而不是
    # summary JSON；worker 只做字段汇总并写入 suite_results，后续成本偏差规则
    # 仍交给 comparison application 服务，避免改动 telemetry 采集层或 fixture runner。
    return {
        "token_in": _sum_int_field(result, "token_in"),
        "token_out": _sum_int_field(result, "token_out"),
        "latency_ms": _sum_int_field(result, "latency_ms"),
    }


def _sum_int_field(value: object, field_name: str) -> int | None:
    values: list[int] = []
    _collect_int_field(value, field_name=field_name, values=values)
    if not values:
        return None
    return sum(values)


def _collect_int_field(
    value: object,
    *,
    field_name: str,
    values: list[int],
) -> None:
    if isinstance(value, Mapping):
        raw_value = value.get(field_name)
        if isinstance(raw_value, int) and not isinstance(raw_value, bool):
            values.append(raw_value)
        for nested_value in value.values():
            _collect_int_field(nested_value, field_name=field_name, values=values)
        return
    if isinstance(value, list):
        for item in value:
            _collect_int_field(item, field_name=field_name, values=values)


def _attach_baseline_comparison(
    *,
    job: BenchmarkEvalJobRecord,
    aggregate_report: dict[str, object],
) -> None:
    # benchmark_eval worker 只负责把当前聚合 artifact 交给版本对比服务，
    # 并把返回结果附加到 summary；它不改变 suite runner 退出码、不改 telemetry，
    # 也不把 comparison 的发布阻断语义混同为任务状态真相。
    aggregate_report["baseline_comparison"] = compare_with_baseline(
        _baseline_suite_key(job.suites),
        aggregate_report,
        candidate_version_tag=job.job_id,
    )


def _baseline_suite_key(suites: tuple[str, ...]) -> str:
    if len(suites) == 1:
        return suites[0]
    return "+".join(suites)


def _format_aggregate_failed_sample_ids(value: object) -> str:
    if not isinstance(value, list) or not value:
        return "-"
    sample_ids = [
        str(sample["sample_id"])
        for sample in value
        if isinstance(sample, Mapping) and sample.get("sample_id") is not None
    ]
    return "|".join(sample_ids) if sample_ids else "-"


def _optional_string(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _log_benchmark_worker_events(
    *,
    job: BenchmarkEvalJobRecord,
    suite_results: list[BenchmarkSuiteExecution],
    reason_code: str | None,
    occurred_at: str,
) -> None:
    worker_events = build_worker_events(
        company_ref=job.company_id,
        role=_role_for_source_channel(job.source_channel),
        channel=Channel(job.source_channel.value),
        job_id=job.job_id,
        business_ref_type=BENCHMARK_EVAL_BUSINESS_REF_TYPE,
        business_ref_id=job.business_ref_id,
        started_task_state=TaskState.RUNNING,
        started_verification_status=VerificationStatus.PENDING,
        verification_task_state=job.task_state,
        verification_status=job.verification_status,
        completed_task_state=job.task_state,
        completed_verification_status=job.verification_status,
        pipeline_name=BENCHMARK_EVAL_JOB_TYPE,
        occurred_at=occurred_at,
        module="benchmark",
    )
    if worker_events[1]["event_type"] == "verification.completed":
        worker_events[1]["reason_codes"] = [reason_code] if reason_code is not None else []
    if reason_code is not None:
        worker_events[2]["reason_codes"] = [reason_code]
        worker_events[2]["failure_type"] = _failure_type_for_reason_code(reason_code)
    for worker_event in worker_events:
        logger.info("benchmark_worker_event %s", worker_event)


def _log_benchmark_task_telemetry(
    *,
    job: BenchmarkEvalJobRecord,
    suite_results: list[BenchmarkSuiteExecution],
    reason_code: str | None,
    occurred_at: str,
    json_summary_path: Path,
    text_report_path: Path,
) -> None:
    telemetry_events = build_backend_task_lifecycle_events(
        module="benchmark",
        company_id=job.company_id,
        role=_role_for_source_channel(job.source_channel),
        channel=job.source_channel.value,
        task_state=job.task_state.value,
        verification_status=job.verification_status.value,
        tool_name=None,
        job_id=job.job_id,
        business_ref_type=BENCHMARK_EVAL_BUSINESS_REF_TYPE,
        business_ref_id=job.business_ref_id,
        occurred_at=occurred_at,
        job_type=BENCHMARK_EVAL_JOB_TYPE,
        created_extra_fields={
            "job_type": BENCHMARK_EVAL_JOB_TYPE,
            "benchmark_suites": list(job.suites),
        },
        completed_extra_fields={
            "job_type": BENCHMARK_EVAL_JOB_TYPE,
            "benchmark_suites": list(job.suites),
            "failed_suites": [suite["suite"] for suite in suite_results if suite["exit_code"] != 0],
            "reason_code": reason_code,
            "json_summary_path": str(json_summary_path),
            "text_report_path": str(text_report_path),
        },
    )
    for telemetry_event in telemetry_events:
        logger.info("benchmark_telemetry %s", telemetry_event)


def _failed_summary_message(reason_code: str | None) -> str:
    if reason_code == "regression_detected":
        return "benchmark eval failed: regression detected"
    if reason_code == "invalid_fixture_input":
        return "benchmark eval failed: invalid fixture input"
    return "benchmark eval failed: runtime exception"


def _failed_reason_text(
    reason_code: str | None,
    suite_results: list[BenchmarkSuiteExecution],
) -> str:
    failing_reasons = [
        f"{suite['suite']}={suite['failure_reason'] or suite['status']}"
        for suite in suite_results
        if suite["exit_code"] != 0
    ]
    prefix = reason_code or "runtime_exception"
    return prefix + (": " + "; ".join(failing_reasons) if failing_reasons else "")


def _failure_type_for_reason_code(reason_code: str | None) -> str:
    if reason_code == "regression_detected":
        return "benchmark_regression"
    if reason_code == "invalid_fixture_input":
        return "benchmark_input_invalid"
    return "benchmark_runtime_exception"


def _aggregate_artifact_paths(job_id: str) -> tuple[Path, Path]:
    job_output_dir = resolve_benchmark_eval_job_output_dir(job_id)
    return (
        job_output_dir / "benchmark_eval_summary.json",
        job_output_dir / "benchmark_eval_report.txt",
    )


def _resolve_fixture_dir(suite_name: str) -> Path:
    env_key = _SUITE_FIXTURE_ENV_BY_NAME.get(suite_name)
    if env_key is None:
        raise ValueError(f"unsupported benchmark suite: {suite_name}")
    configured = os.getenv(env_key)
    if configured:
        return Path(configured).expanduser().resolve()
    return resolve_benchmark_fixture_dir(suite_name)


def _role_for_source_channel(source_channel: SourceChannel) -> str:
    if source_channel is SourceChannel.SYSTEM:
        return "system"
    return "finance"


def _utc_now_isoformat() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
