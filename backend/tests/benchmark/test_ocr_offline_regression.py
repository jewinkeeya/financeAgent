from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from pytest import CaptureFixture

import keeya_worker.pipelines.ocr_benchmark as ocr_benchmark
from keeya_skills.result import SkillResult
from keeya_worker.pipelines.ocr_benchmark import (
    OcrOfflineRegressionRun,
    build_ocr_offline_regression_report,
    render_ocr_offline_regression_report,
    run_ocr_offline_regression_sample,
    run_ocr_offline_regression_suite,
)
from keeya_worker.runtime.benchmark import main as benchmark_main

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "ocr"
FORMAL_EVENT_TYPES = [
    "task.created",
    "task.state_changed",
    "prompt.requested",
    "prompt.completed",
    "verification.completed",
    "business.result_persisted",
    "task.state_changed",
]


def _load_fixture(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _fixture_paths() -> list[Path]:
    return sorted(FIXTURE_DIR.glob("*.json"))


def _fixture_path(name: str) -> Path:
    return FIXTURE_DIR / name


def _copy_fixture_dir(destination: Path) -> Path:
    copied_dir = destination / "fixtures"
    shutil.copytree(FIXTURE_DIR, copied_dir)
    return copied_dir


def _fixture_mapping(value: object) -> Mapping[str, object]:
    assert isinstance(value, Mapping)
    return value


def _run_fixture_regression(path: Path) -> OcrOfflineRegressionRun:
    fixture = _load_fixture(path)
    return run_ocr_offline_regression_sample(fixture)


def test_ocr_offline_regression_samples_match_expected_checker_outputs() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_samples_match_expected_checker_outputs
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    for path in _fixture_paths():
        regression = _run_fixture_regression(path)
        fixture = cast(Mapping[str, object], regression["fixture"])
        checker = cast(Mapping[str, object], regression["checker"])
        normalized_values = cast(Mapping[str, object], regression["normalized_values"])
        expected_core_fields = _fixture_mapping(fixture["expected_core_fields"])

        assert checker["verification_status"] == fixture["expected_verification_status"]
        assert checker["required_action_type"] == fixture["expected_required_action_type"]
        assert checker["reason_codes"] == fixture["expected_reason_codes"]
        if fixture["chain"] == "invoice":
            assert normalized_values["supplier_name"] == expected_core_fields["supplier_name"]
            assert normalized_values["invoice_date"] == expected_core_fields["invoice_date"]
            assert normalized_values["amount_ttc"] == expected_core_fields["amount_ttc"]
        else:
            assert (
                normalized_values["statement_period_start"]
                == expected_core_fields["statement_period_start"]
            )
            assert (
                normalized_values["statement_period_end"]
                == expected_core_fields["statement_period_end"]
            )
            assert (
                normalized_values["transaction_count"]
                == expected_core_fields["transaction_count"]
            )
            assert normalized_values["closing_balance"] == expected_core_fields["closing_balance"]


def test_ocr_offline_regression_statement_pdf_fixture_coverage_is_explicit() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_statement_pdf_fixture_coverage_is_explicit
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    statement_normal = _load_fixture(_fixture_path("statement_normal.json"))
    statement_fail = _load_fixture(_fixture_path("statement_fail.json"))
    statement_unsupported = _load_fixture(_fixture_path("statement_unsupported_format.json"))
    statement_duplicate = _load_fixture(_fixture_path("statement_duplicate_candidates.json"))

    assert statement_normal["source_kind"] == "statement_pdf_electronic"
    assert statement_normal["input_payload"]["file_name"] == "statement.pdf"
    assert statement_normal["input_payload"]["mime_type"] == "application/pdf"
    assert statement_fail["source_kind"] == "statement_pdf_scanned"
    assert statement_fail["input_payload"]["file_name"] == "statement.pdf"
    assert statement_fail["input_payload"]["mime_type"] == "application/pdf"
    # 这里把银行流水 action matrix 的三个特殊入口都固定成 fixture contract，
    # 避免后续只覆盖 PDF 分支，却遗漏 unsupported format 或 duplicate candidates 分支。
    assert statement_unsupported["source_kind"] == "statement_unsupported_format"
    assert statement_unsupported["input_payload"]["file_name"] == "statement.xlsx"
    assert statement_unsupported["input_payload"]["mime_type"] == "application/vnd.ms-excel"
    assert statement_duplicate["source_kind"] == "statement_csv_duplicate_candidates"
    assert statement_duplicate["input_payload"]["file_name"] == "bank_statement_duplicate.csv"
    assert statement_duplicate["input_payload"]["mime_type"] == "text/csv"


def test_ocr_offline_regression_distinguishes_valid_siret_siren_and_invalid_identifier_paths(
) -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_distinguishes_valid_siret_siren_and_invalid_identifier_paths
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    valid_siret = _run_fixture_regression(_fixture_path("auto_confirm_invoice.json"))
    siren_only = _run_fixture_regression(_fixture_path("requires_review_siren_only_invoice.json"))
    invalid_siret = _run_fixture_regression(
        _fixture_path("requires_review_invalid_siret_invoice.json")
    )

    assert valid_siret["normalized_values"]["supplier_siren"] == "12345678901234"
    assert valid_siret["checker"]["verification_status"] == "PASS"
    assert valid_siret["checker"]["required_action_type"] is None
    assert valid_siret["report_sample"]["passed"] is True

    assert siren_only["normalized_values"]["supplier_siren"] == "123456789"
    assert siren_only["checker"]["verification_status"] == "PASS"
    assert siren_only["checker"]["required_action_type"] is None
    assert siren_only["checker"]["failure_type"] is None
    assert siren_only["checker"]["reason_codes"] == []
    assert siren_only["worker_verification_event"].get("required_action_type") is None
    assert siren_only["report_sample"]["passed"] is True

    assert invalid_siret["normalized_values"]["supplier_siren"] == "1234AB5678901X"
    assert invalid_siret["checker"]["verification_status"] == "PASS"
    assert invalid_siret["checker"]["required_action_type"] is None
    assert invalid_siret["checker"]["failure_type"] is None
    assert invalid_siret["checker"]["reason_codes"] == []
    assert invalid_siret["worker_verification_event"].get("required_action_type") is None
    assert invalid_siret["report_sample"]["passed"] is True


def test_ocr_offline_regression_keeps_invoice_fail_action_matrix_boundaries() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_keeps_invoice_fail_action_matrix_boundaries
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    core_field_missing = _run_fixture_regression(_fixture_path("fail_invalid_invoice.json"))
    non_formal_document = _run_fixture_regression(_fixture_path("fail_non_formal_invoice.json"))

    # 这组断言直接对齐 worker/API 已经确认的 OCR action matrix：
    # 缺核心字段仍然需要补件；非正式凭证则是明确无效文件，必须由财务 mark_invalid。
    assert core_field_missing["checker"]["verification_status"] == "FAIL"
    assert core_field_missing["checker"]["required_action_type"] == "upload_missing_file"
    assert core_field_missing["checker"]["failure_type"] == "core_field_missing"
    assert core_field_missing["checker"]["reason_codes"] == [
        "OCR_CORE_FIELD_PARTIAL_MISSING",
        "LEGAL_ELEMENT_RISK",
    ]
    assert core_field_missing["worker_verification_event"]["required_action_type"] == (
        "upload_missing_file"
    )
    assert core_field_missing["report_sample"]["passed"] is True

    assert non_formal_document["checker"]["verification_status"] == "FAIL"
    assert non_formal_document["checker"]["required_action_type"] == "mark_invalid"
    assert non_formal_document["checker"]["failure_type"] == "non_formal_document"
    assert non_formal_document["checker"]["reason_codes"] == ["NON_VOUCHER_DOCUMENT"]
    assert non_formal_document["worker_verification_event"]["required_action_type"] == (
        "mark_invalid"
    )
    assert non_formal_document["report_sample"]["passed"] is True


def test_ocr_offline_regression_keeps_statement_fail_and_duplicate_actions() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_keeps_statement_fail_and_duplicate_actions
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scanned_pdf = _run_fixture_regression(_fixture_path("statement_fail.json"))
    unsupported_format = _run_fixture_regression(
        _fixture_path("statement_unsupported_format.json")
    )
    duplicate_candidates = _run_fixture_regression(
        _fixture_path("statement_duplicate_candidates.json")
    )

    # 扫描 PDF 和 unsupported format 都是银行流水“明确无效”分支，
    # 离线 runner 的 worker/api/report 三类输出必须全部保留 mark_invalid。
    for regression, reason_code, failure_type in [
            (scanned_pdf, "SCANNED_PDF_UNRECOGNIZED", "file_quality"),
        (unsupported_format, "UNSUPPORTED_FORMAT", "input_not_supported"),
    ]:
        assert regression["checker"]["verification_status"] == "FAIL"
        assert regression["checker"]["required_action_type"] == "mark_invalid"
        assert regression["checker"]["failure_type"] == failure_type
        assert regression["checker"]["reason_codes"] == [reason_code]
        assert regression["api_verification_event"]["required_action_type"] == "mark_invalid"
        assert regression["worker_verification_event"]["required_action_type"] == "mark_invalid"
        assert regression["report_sample"]["required_action_type"] == "mark_invalid"
        assert regression["report_sample"]["passed"] is True

    # duplicate_candidates 来自解析结果，但最终动作要对齐 store/worker 的
    # resolve_duplicate 语义；普通 statement WARN 不能吞掉这个人工动作。
    assert duplicate_candidates["checker"]["verification_status"] == "WARN"
    assert duplicate_candidates["checker"]["required_action_type"] == "resolve_duplicate"
    assert duplicate_candidates["checker"]["failure_type"] == "review_required"
    assert duplicate_candidates["checker"]["duplicate_candidates"]
    assert duplicate_candidates["api_verification_event"]["required_action_type"] == (
        "resolve_duplicate"
    )
    assert duplicate_candidates["worker_verification_event"]["required_action_type"] == (
        "resolve_duplicate"
    )
    assert duplicate_candidates["report_sample"]["required_action_type"] == "resolve_duplicate"
    assert duplicate_candidates["report_sample"]["passed"] is True


def test_ocr_offline_regression_uses_formal_event_set_and_consistent_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_uses_formal_event_set_and_consistent_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    for path in _fixture_paths():
        regression = _run_fixture_regression(path)
        fixture = cast(Mapping[str, object], regression["fixture"])
        api_events = regression["api_events"]
        worker_events = cast(list[dict[str, object]], regression["worker_events"])
        api_verification_event = regression["api_verification_event"]
        worker_verification_event = cast(
            dict[str, object], regression["worker_verification_event"]
        )

        assert [event["event_type"] for event in api_events] == FORMAL_EVENT_TYPES
        assert [event["event_type"] for event in worker_events] == [
            "task.started",
            "verification.completed",
            "task.completed",
        ]

        assert api_verification_event["job_id"] == f"job-{fixture['sample_id']}"
        assert worker_verification_event["job_id"] == api_verification_event["job_id"]
        assert (
            worker_verification_event["verification_status"]
            == api_verification_event["verification_status"]
        )
        assert worker_verification_event["reason_codes"] == api_verification_event["reason_codes"]
        assert (
            worker_verification_event.get("required_action_type")
            == api_verification_event.get("required_action_type")
        )
        assert (
            worker_verification_event.get("failure_type")
            == api_verification_event.get("failure_type")
        )
        assert api_verification_event["reason_codes"] == fixture["expected_reason_codes"]


def test_ocr_offline_regression_report_summarizes_invoice_and_statement_fixture_results() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_report_summarizes_invoice_and_statement_fixture_results
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    suite_result = run_ocr_offline_regression_suite(
        [_load_fixture(path) for path in _fixture_paths()]
    )
    regression_samples = suite_result["samples"]
    report = build_ocr_offline_regression_report(regression_samples)

    assert report["suite"] == "ocr_subdomain_offline_regression"
    assert report["total_samples"] == 11
    assert report["passed_samples"] == 11
    assert report["failed_samples"] == 0
    assert report["chain_counts"] == {
        "invoice": 6,
        "statement": 5,
    }
    assert report["verification_status_counts"] == {
        "FAIL": 4,
        "PASS": 4,
        "WARN": 3,
    }
    assert report["sample_type_counts"] == {
        "auto_confirm": 1,
        "hard_fail_core_field_missing": 1,
        "hard_fail_non_formal_document": 1,
        "requires_review": 1,
        "requires_review_invalid_siret": 1,
        "requires_review_siren_only": 1,
        "statement_duplicate_candidates": 1,
        "statement_fail_scanned_pdf": 1,
        "statement_fail_unsupported_format": 1,
        "statement_normal": 1,
        "statement_warn": 1,
    }
    assert report["failing_sample_ids"] == []

    report_samples = {sample["sample_id"]: sample for sample in report["samples"]}
    auto_confirm = report_samples["ocr_auto_confirm_invoice_v1"]
    assert auto_confirm["owner"] == "finance-platform"
    assert auto_confirm["trigger_tags"] == [
        "model_upgrade",
        "prompt_change",
        "tool_change",
        "checker_change",
        "release",
    ]
    assert auto_confirm["mismatches"] == []
    assert report["samples"] == regression_samples

    rendered_report = render_ocr_offline_regression_report(report)
    rendered_lines = rendered_report.splitlines()
    assert rendered_lines[:5] == [
        "suite=ocr_subdomain_offline_regression total_samples=11 passed=11 failed=0",
        "failing_sample_ids=-",
        "chain_counts=invoice:6,statement:5",
        "verification_status_counts=FAIL:4,PASS:4,WARN:3",
        (
            "sample_type_counts=auto_confirm:1,hard_fail_core_field_missing:1,"
            "hard_fail_non_formal_document:1,requires_review:1,"
            "requires_review_invalid_siret:1,requires_review_siren_only:1,"
            "statement_duplicate_candidates:1,statement_fail_scanned_pdf:1,"
            "statement_fail_unsupported_format:1,statement_normal:1,statement_warn:1"
        ),
    ]
    assert (
        "sample_id=ocr_auto_confirm_invoice_v1 owner=finance-platform "
        "trigger_tags=model_upgrade|prompt_change|tool_change|checker_change|release"
    ) in rendered_lines[5]
    assert "mismatches=-" in rendered_lines[5]
    assert (
        "sample_id=ocr_fail_invalid_invoice_v1 owner=finance-platform "
        "trigger_tags=model_upgrade|prompt_change|tool_change|checker_change|release"
    ) in rendered_lines[6]
    assert "required_action_type=upload_missing_file" in rendered_lines[6]
    assert "reason_codes=OCR_CORE_FIELD_PARTIAL_MISSING|LEGAL_ELEMENT_RISK" in (
        rendered_lines[6]
    )
    assert "failure_type=core_field_missing" in rendered_lines[6]
    assert (
        "sample_id=ocr_fail_non_formal_invoice_v1 owner=finance-platform "
        "trigger_tags=model_upgrade|prompt_change|tool_change|checker_change|release"
    ) in rendered_lines[7]
    assert "required_action_type=mark_invalid" in rendered_lines[7]
    assert "reason_codes=NON_VOUCHER_DOCUMENT" in rendered_lines[7]
    assert "failure_type=non_formal_document" in rendered_lines[7]


def test_ocr_offline_regression_uses_job_id_without_task_id() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_uses_job_id_without_task_id
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    for path in _fixture_paths():
        regression = _run_fixture_regression(path)
        for event in regression["api_events"]:
            assert event["job_id"] == f"job-{regression['fixture']['sample_id']}"
            assert "task_id" not in event

        for event in cast(list[dict[str, object]], regression["worker_events"]):
            assert event["job_id"] == f"job-{regression['fixture']['sample_id']}"
            assert "task_id" not in event


def test_ocr_offline_regression_detects_actual_failure_type_mismatches() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_detects_actual_failure_type_mismatches
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    fixture = _load_fixture(FIXTURE_DIR / "fail_invalid_invoice.json")

    def _dispatch_mismatch(_: str, __: object, ___: Mapping[str, object]) -> SkillResult:
        return SkillResult(
            skill="ingestion",
            action="parse_invoice_document",
            status="ok",
            payload={
                "normalized_values": cast(dict[str, object], fixture["expected_core_fields"]),
                "checker": {
                    "verification_status": "FAIL",
                    "required_action_type": "upload_missing_file",
                    "reason_codes": cast(list[str], fixture["expected_reason_codes"]),
                    "failure_type": "amount_triangle_mismatch",
                },
            },
        )

    regression = run_ocr_offline_regression_sample(fixture, dispatch=_dispatch_mismatch)

    report_sample = cast(dict[str, object], regression["report_sample"])
    assert report_sample["failure_type"] == "amount_triangle_mismatch"
    assert report_sample["mismatches"] == [
        'failure_type(expected="core_field_missing" actual="amount_triangle_mismatch")'
    ]

    api_verification_event = regression["api_verification_event"]
    worker_verification_event = regression["worker_verification_event"]
    assert api_verification_event["failure_type"] == "amount_triangle_mismatch"
    assert worker_verification_event["failure_type"] == "amount_triangle_mismatch"


def test_ocr_offline_regression_fixture_dir_runner_writes_json_summary_and_text_report(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_fixture_dir_runner_writes_json_summary_and_text_report
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    runner = getattr(ocr_benchmark, "run_ocr_offline_regression_fixture_dir", None)
    assert callable(runner)

    output_dir = tmp_path / "artifacts"
    result = runner(FIXTURE_DIR, output_dir=output_dir)

    assert result["exit_code"] == 0
    summary_path = Path(result["summary_path"])
    report_path = Path(result["text_report_path"])
    assert summary_path == output_dir / "ocr_offline_regression_summary.json"
    assert report_path == output_dir / "ocr_offline_regression_report.txt"
    assert summary_path.exists()
    assert report_path.exists()

    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["total_samples"] == 11
    assert summary["failing_sample_ids"] == []

    samples = {sample["sample_id"]: sample for sample in summary["samples"]}
    assert samples["ocr_auto_confirm_invoice_v1"]["owner"] == "finance-platform"
    assert samples["ocr_auto_confirm_invoice_v1"]["trigger_tags"] == [
        "model_upgrade",
        "prompt_change",
        "tool_change",
        "checker_change",
        "release",
    ]
    assert samples["ocr_auto_confirm_invoice_v1"]["mismatches"] == []

    rendered_report = report_path.read_text(encoding="utf-8")
    assert "suite=ocr_subdomain_offline_regression total_samples=11 passed=11 failed=0" in (
        rendered_report
    )
    assert "failing_sample_ids=-" in rendered_report
    assert "owner=finance-platform" in rendered_report
    assert "trigger_tags=model_upgrade|prompt_change|tool_change|checker_change|release" in (
        rendered_report
    )


def test_ocr_offline_regression_fixture_dir_runner_fails_when_fixture_expectation_regresses(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_fixture_dir_runner_fails_when_fixture_expectation_regresses
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    runner = getattr(ocr_benchmark, "run_ocr_offline_regression_fixture_dir", None)
    assert callable(runner)

    fixture_dir = _copy_fixture_dir(tmp_path)
    failing_fixture_path = fixture_dir / "auto_confirm_invoice.json"
    failing_fixture = _load_fixture(failing_fixture_path)
    failing_fixture["expected_verification_status"] = "WARN"
    expected_result = cast(dict[str, object], failing_fixture["expected_result"])
    expected_result["expected_verification_status"] = "WARN"
    failing_fixture_path.write_text(
        json.dumps(failing_fixture, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )

    output_dir = tmp_path / "artifacts"
    result = runner(fixture_dir, output_dir=output_dir)

    assert result["exit_code"] == 1
    summary = json.loads(Path(result["summary_path"]).read_text(encoding="utf-8"))
    assert summary["failed_samples"] == 1
    assert summary["failing_sample_ids"] == ["ocr_auto_confirm_invoice_v1"]

    failed_sample = next(
        sample
        for sample in summary["samples"]
        if sample["sample_id"] == "ocr_auto_confirm_invoice_v1"
    )
    assert failed_sample["passed"] is False
    assert failed_sample["mismatches"] == ['verification_status(expected="WARN" actual="PASS")']

    rendered_report = Path(result["text_report_path"]).read_text(encoding="utf-8")
    assert "failing_sample_ids=ocr_auto_confirm_invoice_v1" in rendered_report
    assert 'mismatches=verification_status(expected="WARN" actual="PASS")' in rendered_report


def test_ocr_offline_regression_runtime_cli_returns_2_for_empty_fixture_dir(
    tmp_path: Path,
) -> None:
    # 空 fixture 目录属于输入无效，不应伪装成 regression 失败；
    # runner 需要返回约定的 exit code 2，让调用方区分“样本配置错误”和“样本退化”。
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_runtime_cli_returns_2_for_empty_fixture_dir
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    empty_fixture_dir = tmp_path / "empty-fixtures"
    empty_fixture_dir.mkdir()

    exit_code = benchmark_main(
        [
            "ocr-offline",
            "--fixture-dir",
            str(empty_fixture_dir),
            "--output-dir",
            str(tmp_path / "artifacts"),
        ]
    )

    assert exit_code == 2


def test_ocr_offline_regression_runtime_cli_writes_paths_and_returns_zero(
    tmp_path: Path,
    capsys: CaptureFixture[str],
) -> None:
    # 这是对“可直接运行 suite 入口”的回归保护。
    # 这里直接调用 CLI main，确认成功路径既返回 0，也把 JSON / 文本报告路径打印到 stdout，
    # 这样外部脚本无需解析内部 Python 对象即可消费 runner 产物。
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_runtime_cli_writes_paths_and_returns_zero
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    exit_code = benchmark_main(
        [
            "ocr-offline",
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


def test_ocr_offline_regression_runtime_cli_returns_1_for_real_regression(
    tmp_path: Path,
    capsys: CaptureFixture[str],
) -> None:
    # benchmark 的阻断条件是“fixture 期望与真实回归结果不一致”，
    # 不是 checker 内部出现 WARN/FAIL。
    # 这里故意篡改 fixture 期望，验证 CLI 会显式返回 1 并在 stderr 暴露失败状态，
    # 防止发布脚本把退化结果静默吞掉。
    """
    测试说明：
    测试场景标识：
    test_ocr_offline_regression_runtime_cli_returns_1_for_real_regression
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    fixture_dir = _copy_fixture_dir(tmp_path)
    failing_fixture_path = fixture_dir / "auto_confirm_invoice.json"
    failing_fixture = _load_fixture(failing_fixture_path)
    failing_fixture["expected_verification_status"] = "WARN"
    expected_result = cast(dict[str, object], failing_fixture["expected_result"])
    expected_result["expected_verification_status"] = "WARN"
    failing_fixture_path.write_text(
        json.dumps(failing_fixture, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )

    exit_code = benchmark_main(
        [
            "ocr-offline",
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
