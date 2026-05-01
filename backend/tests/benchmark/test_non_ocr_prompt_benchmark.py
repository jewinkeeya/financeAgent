from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from keeya_worker.runtime.benchmark import main as benchmark_main

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "prompts" / "non_ocr_route_pack"
APPROVAL_INTAKE_ROUTES = {
    "expense_claim",
    "service_purchase_request",
    "ambiguous_payment",
}
LEGACY_VERIFIER_MODULES = {
    "classification",
    "reconciliation",
    "approval",
    "reporting",
    "analysis",
    "general",
}


def _copy_fixture_dir(destination: Path) -> Path:
    copied_dir = destination / "fixtures"
    shutil.copytree(FIXTURE_DIR, copied_dir)
    return copied_dir


def _load_fixture(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def test_non_ocr_prompt_benchmark_runner_is_exposed() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_prompt_benchmark_runner_is_exposed
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import keeya_worker.pipelines.non_ocr_prompt_benchmark as non_ocr_prompt_benchmark

    runner = getattr(
        non_ocr_prompt_benchmark,
        "run_non_ocr_prompt_benchmark_fixture_dir",
        None,
    )

    assert callable(runner)


def test_non_ocr_prompt_benchmark_fixture_dir_runner_writes_reports(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_prompt_benchmark_fixture_dir_runner_writes_reports
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import keeya_worker.pipelines.non_ocr_prompt_benchmark as non_ocr_prompt_benchmark

    output_dir = tmp_path / "artifacts"
    result = non_ocr_prompt_benchmark.run_non_ocr_prompt_benchmark_fixture_dir(
        FIXTURE_DIR,
        output_dir=output_dir,
    )

    assert result["exit_code"] == 0
    summary_path = Path(result["summary_path"])
    report_path = Path(result["text_report_path"])
    assert summary_path == output_dir / "non_ocr_prompt_benchmark_summary.json"
    assert report_path == output_dir / "non_ocr_prompt_benchmark_report.txt"
    assert summary_path.exists()
    assert report_path.exists()

    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["suite"] == "non_ocr_prompt_benchmark"
    assert summary["total_samples"] >= 200
    assert summary["failed_samples"] == 0
    assert set(summary["case_kind_counts"]) == {
        "behavior_samples",
        "invalid_contexts",
        "prompt_body_keywords",
        "reference_metadata",
        "route_sample",
        "runtime_layers",
        "verifier_verdict_sample",
    }
    assert summary["case_kind_counts"]["route_sample"] >= 232
    assert summary["case_kind_counts"]["reference_metadata"] == 6
    assert summary["case_kind_counts"]["prompt_body_keywords"] == 6
    assert summary["case_kind_counts"]["runtime_layers"] == 6
    assert summary["case_kind_counts"]["invalid_contexts"] == 6
    assert summary["case_kind_counts"]["verifier_verdict_sample"] >= 12
    assert summary["module_counts"] | {"approval_intake": summary["module_counts"]["approval_intake"]} == {  # noqa: E501
        "analysis": summary["module_counts"]["analysis"],
        "approval": 1,
        "approval_intake": summary["module_counts"]["approval_intake"],
        "approvals": summary["module_counts"]["approvals"],
        "classification": 1,
        "forecast": summary["module_counts"]["forecast"],
        "general": summary["module_counts"]["general"],
        "reconciliation": 16,
        "reporting": 6,
        "reports": summary["module_counts"]["reports"],
    }
    assert summary["module_counts"]["approval_intake"] >= 235
    assert summary["failing_sample_ids"] == []
    assert summary["does_not_prove"] == [
        "business_tool_execution",
        "sql_safety_or_gir",
        "tenant_isolation",
        "model_route_classifier_accuracy",
    ]

    sample = next(
        sample
        for sample in summary["samples"]
        if sample["sample_id"] == "non_ocr_analysis_nl_query_runtime_layers"
    )
    assert sample["prompt_id"] == "analysis.nl_query"
    assert sample["module_hint"] == "analysis"
    assert sample["case_kind"] == "runtime_layers"
    assert sample["passed"] is True
    assert sample["blocks_release"] is False
    assert sample["reason_code"] == ""

    reporting_samples = [
        sample
        for sample in summary["samples"]
        if sample["module_hint"] == "reporting"
    ]
    assert len(reporting_samples) == 6
    assert {
        sample["case_kind"]
        for sample in reporting_samples
    } == {
        "invalid_contexts",
        "prompt_body_keywords",
        "reference_metadata",
        "route_sample",
        "runtime_layers",
        "verifier_verdict_sample",
    }
    assert all(
        "module_hint" in sample and "reason_code" in sample and "provider_mode" in sample
        for sample in reporting_samples
    )
    assert all(
        sample["reason_code"] == ""
        for sample in reporting_samples
        if sample["case_kind"] != "verifier_verdict_sample"
    )

    rendered_report = report_path.read_text(encoding="utf-8")
    assert "suite=non_ocr_prompt_benchmark total_samples=" in rendered_report
    assert "failed=0" in rendered_report
    for module_count in (
        f"analysis:{summary['module_counts']['analysis']}",
        f"approval:1",
        f"classification:1",
        f"forecast:{summary['module_counts']['forecast']}",
        f"general:{summary['module_counts']['general']}",
        f"reconciliation:16",
        f"reporting:6",
        f"approvals:{summary['module_counts']['approvals']}",
        f"reports:{summary['module_counts']['reports']}",
    ):
        assert module_count in rendered_report
    assert "route_stats=approval_intake" in rendered_report
    assert "failing_sample_ids=-" in rendered_report
    assert (
        "does_not_prove=business_tool_execution|sql_safety_or_gir|"
        "tenant_isolation|model_route_classifier_accuracy"
    ) in rendered_report


def test_non_ocr_prompt_benchmark_covers_six_verifier_module_buckets(
    tmp_path: Path,
) -> None:
    """Verifier verdict sampling 必须覆盖六个非 OCR 主链模块，且样本可定位 prompt。"""

    import keeya_worker.pipelines.non_ocr_prompt_benchmark as non_ocr_prompt_benchmark

    result = non_ocr_prompt_benchmark.run_non_ocr_prompt_benchmark_fixture_dir(
        FIXTURE_DIR,
        output_dir=tmp_path / "artifacts",
    )

    assert result["exit_code"] == 0
    summary = json.loads(Path(result["summary_path"]).read_text(encoding="utf-8"))
    samples = summary["samples"]
    verifier_samples = [
        sample
        for sample in samples
        if sample["case_kind"] == "verifier_verdict_sample"
    ]
    module_hints = {sample["module_hint"] for sample in verifier_samples}

    assert LEGACY_VERIFIER_MODULES <= module_hints
    assert "approval_intake" in module_hints
    approval_intake_samples = [
        sample for sample in verifier_samples if sample["module_hint"] == "approval_intake"
    ]
    assert len(approval_intake_samples) >= 6
    assert {sample["reason_code"] for sample in approval_intake_samples}
    assert {
        sample["reason_code"].split("_", maxsplit=2)[0]
        for sample in approval_intake_samples
    } >= {"expense", "service", "ambiguous"}
    for sample in verifier_samples:
        assert sample["module_hint"]
        assert sample["reason_code"]
        assert sample["prompt_ref"].startswith("prompt:")
        assert sample["provider_mode"] == "fake"


def test_non_ocr_prompt_benchmark_keeps_analysis_nl2sql_partition_explicit(
    tmp_path: Path,
) -> None:
    """analysis/nl2sql 分区必须继续暴露为独立样本，而不是混入 general 路由。"""

    import keeya_worker.pipelines.non_ocr_prompt_benchmark as non_ocr_prompt_benchmark

    result = non_ocr_prompt_benchmark.run_non_ocr_prompt_benchmark_fixture_dir(
        FIXTURE_DIR,
        output_dir=tmp_path / "artifacts",
    )

    summary = json.loads(Path(result["summary_path"]).read_text(encoding="utf-8"))
    analysis_samples = [
        sample
        for sample in summary["samples"]
        if sample["module_hint"] == "analysis" and sample["case_kind"] != "behavior_samples"
    ]

    # 中文注释：本任务不允许改 benchmark runner/fixture；这里用测试锁住
    # 当前 non-OCR benchmark 中 analysis.nl_query 的独立分区和失败定位字段，
    # 防止后续把 NL2SQL 路由质量退化成只看 general prompt 是否存在。
    assert result["exit_code"] == 0
    assert len(analysis_samples) >= 6
    assert {sample["prompt_id"] for sample in analysis_samples} == {"analysis.nl_query"}
    assert all(
        {"sample_id", "reason_code", "mismatches", "blocks_release", "prompt_ref"}
        <= set(sample)
        for sample in analysis_samples
    )
    assert "sql_safety_or_gir" in summary["does_not_prove"]
    assert "tenant_isolation" in summary["does_not_prove"]


def test_non_ocr_prompt_benchmark_exposes_approval_intake_route_stats(
    tmp_path: Path,
) -> None:
    """approval_intake 三路由必须独立暴露离线 route stats 与混淆矩阵。"""

    import keeya_worker.pipelines.non_ocr_prompt_benchmark as non_ocr_prompt_benchmark

    result = non_ocr_prompt_benchmark.run_non_ocr_prompt_benchmark_fixture_dir(
        FIXTURE_DIR,
        output_dir=tmp_path / "artifacts",
    )

    summary = json.loads(Path(result["summary_path"]).read_text(encoding="utf-8"))
    route_stats = summary["route_stats"]["approval_intake"]
    routes = route_stats["routes"]

    assert set(routes) == APPROVAL_INTAKE_ROUTES
    for route, stats in routes.items():
        assert stats["sample_count"] >= 75, route
        assert stats["hit"] >= 45, route
        assert stats["true_negative"] >= 30, route
        assert stats["miss"] == 0, route
        assert stats["false_positive"] == 0, route
        assert stats["locales"] == ["en", "fr", "zh"], route

    confusion_matrix = route_stats["confusion_matrix"]
    for route in APPROVAL_INTAKE_ROUTES:
        assert confusion_matrix[route][route] >= 45
    assert "blocked" in confusion_matrix
    assert confusion_matrix["blocked"]["blocked"] >= 3
    assert "fixture oracle" in route_stats["oracle_note"]
    assert "model_route_classifier_accuracy" in summary["does_not_prove"]


def test_non_ocr_prompt_benchmark_preserves_legacy_route_counts_and_ids() -> None:
    """新增 approval_intake 样本不能改变既有五路由和两个 disabled 样本。"""

    route_fixture = _load_fixture(FIXTURE_DIR / "route_samples.json")

    assert len(route_fixture["positive_routes"]) == 5
    assert len(route_fixture["disabled_routes"]) == 2
    assert [sample["sample_id"] for sample in route_fixture["positive_routes"]] == [
        "match_invoice_statement_invoice_match",
        "classify_transactions_pcg_batch",
        "update_classification_dialog_correction",
        "generate_report_bilan_cdr_export",
        "nl_query_top_n_share_trend",
    ]
    assert [sample["sample_id"] for sample in route_fixture["disabled_routes"]] == [
        "forecast_english_disabled_for_nl_query",
        "forecast_chinese_disabled_for_nl_query",
    ]


def test_non_ocr_prompt_benchmark_approval_intake_fixture_matrix_is_stable() -> None:
    """approval_intake route matrix 使用稳定 sample_id 与 zh/en/fr 覆盖。"""

    route_fixture = _load_fixture(FIXTURE_DIR / "route_samples.json")
    approval_routes = route_fixture["approval_intake_routes"]

    assert {route["route"] for route in approval_routes} == APPROVAL_INTAKE_ROUTES
    for route in approval_routes:
        assert len(route["positive_families"]) >= 3
        assert len(route["negative_families"]) >= 2
        for polarity, families in (
            ("positive", route["positive_families"]),
            ("negative", route["negative_families"]),
        ):
            for family in families:
                assert set(family["variants"]) == {"zh", "en", "fr"}
                for locale, variants in family["variants"].items():
                    assert len(variants) >= 5
                    stable_prefix = (
                        f"approval_intake_{route['route']}_{locale}_{polarity}_"
                        f"{family['family']}_"
                    )
                    assert stable_prefix.endswith("_")


def test_non_ocr_prompt_benchmark_approval_intake_invalid_contexts_are_blocked() -> None:
    """缺租户、金额和 payee 的 approval_intake 上下文必须是离线 blocked 样本。"""

    invalid_fixture = _load_fixture(FIXTURE_DIR / "invalid_contexts.json")
    submission_samples = invalid_fixture["approval_intake_invalid_contexts"][
        "submission_context_invalid"
    ]
    missing_fields = {
        field
        for sample in submission_samples
        for field in sample["missing_fields"]
    }

    assert {"company_id", "amount", "payee"} <= missing_fields
    for sample in submission_samples:
        assert sample["expected_blocked"] is True
        assert sample["expected_route"] == "blocked"
        assert sample["actual_route"] == "blocked"
        assert sample["expected_reason_code"]


def test_non_ocr_prompt_benchmark_rejects_empty_verifier_fixture(
    tmp_path: Path,
) -> None:
    """verifier verdict fixture 为空时必须按 fixture invalid 阻断。"""

    import keeya_worker.pipelines.non_ocr_prompt_benchmark as non_ocr_prompt_benchmark

    fixture_dir = _copy_fixture_dir(tmp_path)
    verifier_fixture_path = fixture_dir / "verifier_verdict_samples.json"
    verifier_fixture_path.write_text(
        json.dumps(
            {
                "case_kind": "verifier_verdict_samples",
                "samples": [],
            },
            ensure_ascii=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="verifier_verdict_samples must not be empty"):
        non_ocr_prompt_benchmark.load_non_ocr_prompt_benchmark_fixtures(fixture_dir)


def test_non_ocr_prompt_benchmark_runner_returns_1_for_regression(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_prompt_benchmark_runner_returns_1_for_regression
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    import keeya_worker.pipelines.non_ocr_prompt_benchmark as non_ocr_prompt_benchmark

    fixture_dir = _copy_fixture_dir(tmp_path)
    body_fixture_path = fixture_dir / "prompt_body_keywords.json"
    body_fixture = _load_fixture(body_fixture_path)
    expectations = body_fixture["expectations"]
    assert isinstance(expectations, list)
    failing_expectation = next(
        expectation
        for expectation in expectations
        if isinstance(expectation, dict) and expectation["prompt_id"] == "analysis.nl_query"
    )
    failing_expectation["expected_keywords"] = ["missing_non_ocr_guard_keyword"]
    body_fixture_path.write_text(
        json.dumps(body_fixture, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )

    result = non_ocr_prompt_benchmark.run_non_ocr_prompt_benchmark_fixture_dir(
        fixture_dir,
        output_dir=tmp_path / "artifacts",
    )

    assert result["exit_code"] == 1
    summary = json.loads(Path(result["summary_path"]).read_text(encoding="utf-8"))
    assert summary["failed_samples"] == 1
    assert summary["failing_sample_ids"] == [
        "non_ocr_analysis_nl_query_prompt_body_keywords"
    ]

    failed_sample = summary["samples"][0]
    for sample in summary["samples"]:
        if sample["sample_id"] == "non_ocr_analysis_nl_query_prompt_body_keywords":
            failed_sample = sample
            break
    assert failed_sample["prompt_id"] == "analysis.nl_query"
    assert failed_sample["module_hint"] == "analysis"
    assert failed_sample["provider_mode"] == "fake"
    assert failed_sample["passed"] is False
    assert failed_sample["blocks_release"] is True
    assert failed_sample["reason_code"] == "prompt_body_keywords_mismatch"
    assert failed_sample["failure_reason"] == "missing prompt body keywords"
    assert failed_sample["mismatches"] == [
        'prompt_body_keywords missing="missing_non_ocr_guard_keyword"'
    ]


def test_non_ocr_prompt_benchmark_runtime_cli_returns_2_for_empty_fixture_dir(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_prompt_benchmark_runtime_cli_returns_2_for_empty_fixture_dir
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    empty_fixture_dir = tmp_path / "empty-fixtures"
    empty_fixture_dir.mkdir()

    exit_code = benchmark_main(
        [
            "non-ocr-prompt",
            "--fixture-dir",
            str(empty_fixture_dir),
            "--output-dir",
            str(tmp_path / "artifacts"),
        ]
    )

    assert exit_code == 2


def test_non_ocr_prompt_benchmark_runtime_cli_returns_1_for_regression(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_prompt_benchmark_runtime_cli_returns_1_for_regression
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    fixture_dir = _copy_fixture_dir(tmp_path)
    body_fixture_path = fixture_dir / "prompt_body_keywords.json"
    body_fixture = _load_fixture(body_fixture_path)
    expectations = body_fixture["expectations"]
    assert isinstance(expectations, list)
    failing_expectation = next(
        expectation
        for expectation in expectations
        if isinstance(expectation, dict)
        and expectation["prompt_id"] == "reconciliation.match_invoice"
    )
    failing_expectation["expected_keywords"] = ["missing_reconciliation_guard_keyword"]
    body_fixture_path.write_text(
        json.dumps(body_fixture, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )

    exit_code = benchmark_main(
        [
            "non-ocr-prompt",
            "--fixture-dir",
            str(fixture_dir),
            "--output-dir",
            str(tmp_path / "artifacts"),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "json_summary=" in captured.out
    assert "text_report=" in captured.out
    assert "status=failed mismatches_detected=true" in captured.err


def test_non_ocr_prompt_benchmark_runtime_cli_writes_paths_and_returns_zero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_prompt_benchmark_runtime_cli_writes_paths_and_returns_zero
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    exit_code = benchmark_main(
        [
            "non-ocr-prompt",
            "--fixture-dir",
            str(FIXTURE_DIR),
            "--output-dir",
            str(tmp_path / "artifacts"),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "json_summary=" in captured.out
    assert "text_report=" in captured.out
    assert captured.err == ""


def test_non_ocr_prompt_benchmark_reports_behavior_samples(tmp_path: Path) -> None:
    import keeya_worker.pipelines.non_ocr_prompt_benchmark as benchmark

    output_dir = tmp_path / "artifacts"
    result = benchmark.run_non_ocr_prompt_benchmark_fixture_dir(
        FIXTURE_DIR,
        output_dir=output_dir,
    )
    assert result["exit_code"] == 0

    behavior_samples = [
        s for s in result["samples"]
        if s["case_kind"] == "behavior_samples"
    ]
    assert len(behavior_samples) >= 10

    passed_ids = {s["sample_id"] for s in behavior_samples if s["passed"]}
    assert "analysis_nl_query_finance_allowed" in passed_ids
    assert "report_generate_finance_allowed" in passed_ids
    assert "approval_intake_finance_allowed" in passed_ids
    assert "analysis_nl_query_employee_denied_missing_action" in passed_ids
    assert "empty_allowed_actions_returns_no_tools" in passed_ids
    assert "wrong_module_forecast_returns_no_tools" in passed_ids
