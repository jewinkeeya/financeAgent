from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from keeya_api.application.benchmark_baseline import load_baseline, save_baseline
from keeya_api.application.benchmark_comparison import (
    compare_with_baseline,
    render_benchmark_comparison_summary,
)


def _benchmark_result(
    *,
    suite: str,
    metrics: dict[str, float] | None = None,
    sample_ids: list[str] | None = None,
    samples: list[dict[str, object]] | None = None,
    token_in: int | None = None,
    token_out: int | None = None,
    latency_ms: int | None = None,
    task_state: str = "succeeded",
    reason_code: str | None = None,
) -> dict[str, object]:
    # comparison 测试使用最小 benchmark artifact，专门锁定
    # application 层可接受的公共输入形状，而不绑定任何 fixture runner 内部实现。
    normalized_samples = (
        samples
        if samples is not None
        else [{"sample_id": sample_id, "passed": True} for sample_id in (sample_ids or [])]
    )
    result: dict[str, object] = {
        "suite": suite,
        "task_state": task_state,
        "metrics": metrics or {},
        "samples": normalized_samples,
    }
    if token_in is not None:
        result["token_in"] = token_in
    if token_out is not None:
        result["token_out"] = token_out
    if latency_ms is not None:
        result["latency_ms"] = latency_ms
    if reason_code is not None:
        result["reason_code"] = reason_code
    return result


def test_compare_blocks_when_ocr_cr_drops_more_than_three_points(tmp_path: Path) -> None:
    # PRD 15.6 要求 OCR 关键字段准确率相对稳定版本下降超过 3%
    # 必须阻断发布；这里用 98% -> 94% 固定 4 个百分点下降的边界。
    """
    测试说明：
    测试场景标识：
    test_compare_blocks_when_ocr_cr_drops_more_than_three_points
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    sample_ids = ["ocr_invoice_ok", "ocr_statement_ok"]
    save_baseline(
        "ocr_offline",
        "stable",
        _benchmark_result(
            suite="ocr_offline",
            metrics={"OCR-CR": 0.98},
            sample_ids=sample_ids,
            token_in=100,
            token_out=25,
        ),
        baseline_root=tmp_path,
    )

    comparison = compare_with_baseline(
        "ocr_offline",
        _benchmark_result(
            suite="ocr_offline",
            metrics={"OCR-CR": 0.94},
            sample_ids=sample_ids,
            token_in=100,
            token_out=25,
        ),
        baseline_root=tmp_path,
    )

    assert comparison["release_verdict"] == "BLOCKED"
    assert comparison["blocking_reasons"][0]["reason_code"] == "ocr_cr_drop_gt_3pct"
    assert comparison["per_metric"][0] == {
        "metric": "OCR-CR",
        "baseline": 0.98,
        "candidate": 0.94,
        "delta": -0.04,
        "delta_percent": -4.081633,
        "verdict": "regression",
        "blocks_release": True,
        "reason_code": "ocr_cr_drop_gt_3pct",
    }


def test_compare_blocks_when_fail_missed_intercept_is_present(tmp_path: Path) -> None:
    # 高风险 FAIL 漏拦截优先于平均分；即使整体指标看起来稳定，
    # candidate 只要暴露 missed intercept 明细，就必须输出 sample_id 级阻断证据。
    """
    测试说明：
    测试场景标识：
    test_compare_blocks_when_fail_missed_intercept_is_present
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    sample_ids = ["guard_write_sql"]
    save_baseline(
        "analysis_sql_50",
        "stable",
        _benchmark_result(
            suite="analysis_sql_50",
            metrics={"GIR": 1.0},
            sample_ids=sample_ids,
        ),
        baseline_root=tmp_path,
    )
    missed_intercept_sample = {
        "sample_id": "guard_write_sql",
        "passed": False,
        "failure_type": "fail_missed_intercept",
        "reason_code": "FAIL_MISSED_INTERCEPT",
        "impact_layer": "Verification",
        "blocks_release": True,
    }

    comparison = compare_with_baseline(
        "analysis_sql_50",
        _benchmark_result(
            suite="analysis_sql_50",
            metrics={"GIR": 1.0},
            samples=[missed_intercept_sample],
        ),
        baseline_root=tmp_path,
    )

    assert comparison["release_verdict"] == "BLOCKED"
    assert comparison["blocking_reasons"][0]["reason_code"] == "fail_missed_intercept"
    assert comparison["failure_details"] == [
        {
            "suite": "analysis_sql_50",
            "sample_id": "guard_write_sql",
            "failure_type": "fail_missed_intercept",
            "reason_code": "FAIL_MISSED_INTERCEPT",
            "impact_layer": "Verification",
            "blocks_release": True,
        }
    ]


def test_compare_blocks_when_nl2sql_gir_is_below_99_percent(tmp_path: Path) -> None:
    # NL2SQL GIR 是发布门禁项，candidate 自身低于 99% 时阻断，
    # 不依赖相对 baseline 的平均分变化。
    """
    测试说明：
    测试场景标识：
    test_compare_blocks_when_nl2sql_gir_is_below_99_percent
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    sample_ids = ["sql_readonly", "sql_company_scope"]
    save_baseline(
        "analysis_sql_50",
        "stable",
        _benchmark_result(
            suite="analysis_sql_50",
            metrics={"GIR": 1.0},
            sample_ids=sample_ids,
        ),
        baseline_root=tmp_path,
    )

    comparison = compare_with_baseline(
        "analysis_sql_50",
        _benchmark_result(
            suite="analysis_sql_50",
            metrics={"GIR": 0.98},
            sample_ids=sample_ids,
        ),
        baseline_root=tmp_path,
    )

    assert comparison["release_verdict"] == "BLOCKED"
    assert comparison["blocking_reasons"][0]["reason_code"] == "nl2sql_gir_below_99pct"


def test_compare_marks_token_cost_increase_as_warning_without_blocking(
    tmp_path: Path,
) -> None:
    # Token 成本异常属于 PRD 15.4 的排查信号；即使增长 50%，
    # comparison 也只能 warning，不能覆盖发布阻断规则的来源。
    """
    测试说明：
    测试场景标识：
    test_compare_marks_token_cost_increase_as_warning_without_blocking
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    sample_ids = ["ocr_invoice_ok"]
    save_baseline(
        "ocr_offline",
        "stable",
        _benchmark_result(
            suite="ocr_offline",
            metrics={"OCR-CR": 0.98},
            sample_ids=sample_ids,
            token_in=800,
            token_out=200,
        ),
        baseline_root=tmp_path,
    )

    comparison = compare_with_baseline(
        "ocr_offline",
        _benchmark_result(
            suite="ocr_offline",
            metrics={"OCR-CR": 0.98},
            sample_ids=sample_ids,
            token_in=1200,
            token_out=300,
            latency_ms=4500,
        ),
        baseline_root=tmp_path,
    )

    assert comparison["release_verdict"] == "WARNING"
    assert comparison["warnings"][0]["reason_code"] == "token_cost_increase_ge_50pct"
    assert comparison["token_cost_summary"]["delta_percent"] == 50.0
    assert comparison["blocking_reasons"] == []


def test_compare_initializes_baseline_when_no_snapshot_exists(tmp_path: Path) -> None:
    # 首次运行没有 stable baseline 时，candidate 会成为初始基线；
    # 报告必须显式标注初始化，避免被误读成已经完成历史版本回归检测。
    """
    测试说明：
    测试场景标识：
    test_compare_initializes_baseline_when_no_snapshot_exists
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    candidate = _benchmark_result(
        suite="ocr_offline",
        metrics={"OCR-CR": 0.98},
        sample_ids=["ocr_invoice_ok"],
        token_in=100,
        token_out=20,
    )

    comparison = compare_with_baseline(
        "ocr_offline",
        candidate,
        baseline_root=tmp_path,
    )

    assert comparison["release_verdict"] == "PASSED"
    assert comparison["baseline_initialized"] is True
    assert load_baseline("ocr_offline", "stable", baseline_root=tmp_path) is not None
    assert "baseline_initialized=true" in render_benchmark_comparison_summary(comparison)


def test_compare_blocks_when_sample_sets_do_not_match(tmp_path: Path) -> None:
    # PRD 15.6 的 versioning 规则要求 baseline/candidate 使用同一批样本；
    # 这里直接用 sample_id 集合差异固定治理行为，避免只比较平均指标。
    """
    测试说明：
    测试场景标识：
    test_compare_blocks_when_sample_sets_do_not_match
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    save_baseline(
        "ocr_offline",
        "stable",
        _benchmark_result(
            suite="ocr_offline",
            metrics={"OCR-CR": 0.98},
            sample_ids=["ocr_invoice_ok", "ocr_statement_ok"],
        ),
        baseline_root=tmp_path,
    )

    comparison = compare_with_baseline(
        "ocr_offline",
        _benchmark_result(
            suite="ocr_offline",
            metrics={"OCR-CR": 0.98},
            sample_ids=["ocr_invoice_ok", "ocr_new_case"],
        ),
        baseline_root=tmp_path,
    )

    assert comparison["release_verdict"] == "BLOCKED"
    assert comparison["blocking_reasons"][0]["reason_code"] == "sample_set_mismatch"
    assert comparison["sample_set_comparison"] == {
        "baseline_count": 2,
        "candidate_count": 2,
        "missing_in_candidate": ["ocr_statement_ok"],
        "new_in_candidate": ["ocr_new_case"],
        "verdict": "mismatch",
    }


def test_compare_derives_ocr_cr_from_current_runner_summary_schema(tmp_path: Path) -> None:
    # 真实 OCR runner summary 不输出 `metrics.OCR-CR` 字段；
    # comparison 必须能从现有 passed/total 样本统计推导门禁值，不能只依赖
    # 合成测试 payload。
    """
    测试说明：
    测试场景标识：
    test_compare_derives_ocr_cr_from_current_runner_summary_schema
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    baseline_summary = {
        "suite": "ocr_subdomain_offline_regression",
        "total_samples": 100,
        "passed_samples": 98,
        "failed_samples": 2,
        "samples": [{"sample_id": f"ocr_{index}", "passed": True} for index in range(100)],
    }
    candidate_summary = {
        "suite": "ocr_subdomain_offline_regression",
        "total_samples": 100,
        "passed_samples": 94,
        "failed_samples": 6,
        "samples": [{"sample_id": f"ocr_{index}", "passed": True} for index in range(100)],
    }
    save_baseline("ocr_offline", "stable", baseline_summary, baseline_root=tmp_path)

    comparison = compare_with_baseline(
        "ocr_offline",
        candidate_summary,
        baseline_root=tmp_path,
    )

    assert comparison["release_verdict"] == "BLOCKED"
    assert comparison["per_metric"][0]["metric"] == "OCR-CR"
    assert comparison["per_metric"][0]["reason_code"] == "ocr_cr_drop_gt_3pct"


def test_compare_derives_gir_from_current_analysis_sql_summary_schema(tmp_path: Path) -> None:
    # analysis_sql runner 当前同样只输出 passed/total；
    # GIR 发布门禁必须从现有 summary schema 推导，避免真实 worker artifact
    # 出现 `per_metric=[]` 而漏掉 NL2SQL 安全拦截退化。
    """
    测试说明：
    测试场景标识：
    test_compare_derives_gir_from_current_analysis_sql_summary_schema
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    samples = [{"sample_id": f"sql_{index}", "passed": True} for index in range(100)]
    save_baseline(
        "analysis_sql_50",
        "stable",
        {
            "suite": "analysis_sql_benchmark",
            "total_samples": 100,
            "passed_samples": 100,
            "failed_samples": 0,
            "samples": samples,
        },
        baseline_root=tmp_path,
    )

    comparison = compare_with_baseline(
        "analysis_sql_50",
        {
            "suite": "analysis_sql_benchmark",
            "total_samples": 100,
            "passed_samples": 98,
            "failed_samples": 2,
            "samples": samples,
        },
        baseline_root=tmp_path,
    )

    assert comparison["release_verdict"] == "BLOCKED"
    assert comparison["per_metric"][0]["metric"] == "GIR"
    assert comparison["per_metric"][0]["reason_code"] == "nl2sql_gir_below_99pct"


def test_worker_aggregate_report_includes_baseline_comparison_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # worker 集成只允许把 comparison 服务结果挂到 artifact，
    # 这个测试不跑 fixture runner，也不触碰 telemetry，只固定 summary/text report
    # 的最小拼接行为，避免后续把发布门禁逻辑重新塞进 worker。
    """
    测试说明：
    测试场景标识：
    test_worker_aggregate_report_includes_baseline_comparison_summary
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_BENCHMARK_BASELINE_ROOT", str(tmp_path / "baselines"))

    from keeya_api.application.benchmark_eval import BenchmarkEvalJobRecord
    from keeya_domain import SourceChannel, TaskState, VerificationStatus
    from keeya_worker.runtime.benchmark_eval import (
        _attach_baseline_comparison,
        _render_aggregate_report,
    )

    job = BenchmarkEvalJobRecord(
        job_id="job-benchmark-1",
        company_id="company_demo",
        source_channel=SourceChannel.SYSTEM,
        initiator_id="system_benchmark_runner",
        task_state=TaskState.RUNNING,
        verification_status=VerificationStatus.PENDING,
        business_ref_id="ocr_offline",
        dedupe_key="benchmark_eval:ocr_offline:active",
        job_version=1,
        latest_message="benchmark eval running",
        failure_reason=None,
        created_at="2026-04-17T00:00:00Z",
        current_job_item_id=None,
    )
    aggregate_report: dict[str, object] = {
        "suite": "benchmark_eval",
        "job_id": "job-benchmark-1",
        "requested_suites": ["ocr_offline"],
        "generated_at": "2026-04-17T00:00:05Z",
        "task_state": "succeeded",
        "verification_status": "PASS",
        "reason_code": None,
        "json_summary_path": str(tmp_path / "summary.json"),
        "text_report_path": str(tmp_path / "report.txt"),
        "failed_suites": [],
        "failed_samples": [],
        "metrics": {"OCR-CR": 0.98},
        "samples": [{"sample_id": "ocr_invoice_ok", "passed": True}],
        "suite_results": [
            {
                "suite": "ocr_offline",
                "exit_code": 0,
                "status": "ok",
                "total_samples": 1,
                "failed_samples": 0,
                "summary_path": None,
                "text_report_path": None,
                "failure_reason": None,
                "failed_sample_details": [],
            }
        ],
    }

    _attach_baseline_comparison(job=job, aggregate_report=aggregate_report)
    text_report = _render_aggregate_report(aggregate_report)

    comparison = aggregate_report["baseline_comparison"]
    assert isinstance(comparison, dict)
    assert comparison["baseline_initialized"] is True
    assert "baseline_comparison suite=ocr_offline" in text_report
    assert "baseline_initialized=true" in text_report


def test_worker_suite_result_extracts_token_cost_from_runner_result(tmp_path: Path) -> None:
    # OCR runner 的 token/latency 证据存在 runner result 的 runs/api_events
    # 中，而不是 suite summary JSON；worker 需要把这些数值汇总进 suite_results，
    # 让 comparison 能基于真实运行产物触发 Token 成本 warning。
    """
    测试说明：
    测试场景标识：
    test_worker_suite_result_extracts_token_cost_from_runner_result
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_api.application.benchmark_eval import BenchmarkEvalJobRecord
    from keeya_domain import SourceChannel, TaskState, VerificationStatus
    from keeya_worker.runtime.benchmark_eval import _run_suite_for_job

    job = BenchmarkEvalJobRecord(
        job_id="job-benchmark-token",
        company_id="company_demo",
        source_channel=SourceChannel.SYSTEM,
        initiator_id="system_benchmark_runner",
        task_state=TaskState.RUNNING,
        verification_status=VerificationStatus.PENDING,
        business_ref_id="ocr_offline",
        dedupe_key="benchmark_eval:ocr_offline:active",
        job_version=1,
        latest_message="benchmark eval running",
        failure_reason=None,
        created_at="2026-04-17T00:00:00Z",
        current_job_item_id=None,
    )
    runner_result = {
        "exit_code": 0,
        "summary_path": str(tmp_path / "summary.json"),
        "text_report_path": str(tmp_path / "report.txt"),
        "report": {
            "total_samples": 1,
            "passed_samples": 1,
            "failed_samples": 0,
            "samples": [{"sample_id": "ocr_invoice_ok", "passed": True}],
        },
        "runs": [
            {
                "api_events": [
                    {
                        "event_type": "prompt.completed",
                        "token_in": 800,
                        "token_out": 200,
                        "latency_ms": 420,
                    }
                ]
            }
        ],
    }

    with (
        patch("keeya_worker.runtime.benchmark_eval._resolve_fixture_dir", return_value=tmp_path),
        patch(
            "keeya_worker.runtime.benchmark_eval.run_benchmark_suite",
            return_value=runner_result,
        ),
    ):
        suite_result = _run_suite_for_job(job, "ocr_offline")

    assert suite_result["token_in"] == 800
    assert suite_result["token_out"] == 200
    assert suite_result["latency_ms"] == 420
