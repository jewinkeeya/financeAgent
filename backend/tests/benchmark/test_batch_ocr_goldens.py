from __future__ import annotations

import pytest

from keeya_worker.pipelines.ocr_benchmark import build_ocr_offline_regression_report
from keeya_worker.pipelines.prompt_benchmark import build_ocr_prompt_benchmark_report


def test_batch_ocr_runner_summary_exposes_release_gate_metrics_without_telemetry() -> None:
    """
    测试说明：
    测试场景标识：
    test_batch_ocr_runner_summary_exposes_release_gate_metrics_without_telemetry
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    report = build_ocr_offline_regression_report(
        [
            {
                "chain": "invoice",
                "sample_id": "batch_file_pass",
                "owner": "finance-platform",
                "trigger_tags": ["release"],
                "sample_type": "auto_confirm",
                "verification_status": "PASS",
                "required_action_type": None,
                "failure_type": None,
                "reason_codes": [],
                "passed": True,
                "mismatches": [],
            },
            {
                "chain": "invoice",
                "sample_id": "batch_file_fail",
                "owner": "finance-platform",
                "trigger_tags": ["release"],
                "sample_type": "hard_fail_non_formal_document",
                "verification_status": "FAIL",
                "required_action_type": "mark_invalid",
                "failure_type": "non_formal_document",
                "reason_codes": ["non_formal_document"],
                "passed": False,
                "mismatches": ["verification_status mismatch"],
            },
        ]
    )

    assert report["batch_ocr_cr"] == pytest.approx(0.5)
    assert report["single_ocr_cr"] == pytest.approx(0.5)
    assert report["failed_samples"] == 1
    assert report["failing_sample_ids"] == ["batch_file_fail"]
    assert report["blocks_release"] is True
    assert report["release_blocking_reasons"] == ["batch_file_fail"]
    assert "telemetry_events" not in report


def test_prompt_runner_summary_exposes_prompt_cr_and_failed_samples() -> None:
    """
    测试说明：
    测试场景标识：
    test_prompt_runner_summary_exposes_prompt_cr_and_failed_samples
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    report = build_ocr_prompt_benchmark_report(
        [
            {
                "sample_id": "prompt_pass",
                "prompt_id": "ocr.parse_invoice_document",
                "role": "finance",
                "channel": "desktop",
                "case_kind": "runtime_layers",
                "passed": True,
                "blocks_release": False,
                "failure_reason": "",
                "mismatches": [],
            },
            {
                "sample_id": "prompt_fail",
                "prompt_id": "ocr.parse_invoice_document",
                "role": "employee",
                "channel": "team_bot",
                "case_kind": "prompt_body_keywords",
                "passed": False,
                "blocks_release": True,
                "failure_reason": "missing prompt body keywords",
                "mismatches": ["missing keyword"],
            },
        ]
    )

    assert report["prompt_cr"] == pytest.approx(0.5)
    assert report["failed_samples"] == 1
    assert report["failing_sample_ids"] == ["prompt_fail"]
    assert report["blocks_release"] is True
    assert report["release_blocking_reasons"] == ["prompt_fail"]
