from __future__ import annotations

from pathlib import Path

import pytest

from keeya_worker.pipelines.ingestion_release_gate import (
    BANK_STATEMENT_PASS_WARN_RATE_THRESHOLD,
    OCR_AUTO_CONFIRM_PASS_RATE_THRESHOLD,
    build_ingestion_release_gate,
)
from keeya_worker.pipelines.ocr_benchmark import build_ocr_offline_regression_report

INVOICE_PROMPT_REF = "backend/prompts/tasks/ingestion/parse_invoice_document.md"
STATEMENT_PROMPT_REF = "backend/prompts/tasks/ingestion/parse_bank_statement.md"
PRD09_JOB_COUNT_OK = {
    "bank_statement": {
        "eligible_sample_count": 2,
        "produced_downstream_job_count": 2,
    },
    "voucher_without_approved_approval": {
        "eligible_sample_count": 1,
        "produced_downstream_job_count": 0,
    },
    "voucher_with_approved_approval": {
        "eligible_sample_count": 1,
        "produced_downstream_job_count": 1,
    },
}
TERMINAL_DISTRIBUTION_OK = {
    "classification": {"succeeded": 2, "failed_recoverable": 1, "failed_terminal": 0},
    "reconciliation": {"succeeded": 1, "failed_recoverable": 0, "failed_terminal": 1},
}
LIVE_SMOKE_EVIDENCE_OK = {
    "invoice": {
        "artifact_path": "output/verification/invoice-live-smoke-summary.json",
        "mode": "live",
        "pass_rate": 1.0,
        "sample_count": 5,
        "fail_samples": [],
        "reason_codes": [],
        "samples": [
            {
                "sample_id": f"invoice-live-{index}",
                "sample_hash": f"sha256:invoice-live-{index}",
                "tenant_id": "company_demo",
                "latency_ms": 800 + index,
                "reason_code": "",
                "verdict": "PASS",
                "business_result_generated": True,
                "job_id": f"live-smoke:invoice:invoice-live-{index}",
                "provider_mode": "live",
                "prompt_ref": INVOICE_PROMPT_REF,
            }
            for index in range(5)
        ],
    },
    "ocr": {
        "artifact_path": "output/verification/invoice-live-smoke-summary.json",
        "mode": "live",
        "pass_rate": 1.0,
        "sample_count": 5,
        "fail_samples": [],
        "reason_codes": [],
        "samples": [
            {
                "sample_id": f"ocr-live-{index}",
                "sample_hash": f"sha256:ocr-live-{index}",
                "tenant_id": "company_demo",
                "latency_ms": 700 + index,
                "reason_code": "",
                "verdict": "PASS",
                "business_result_generated": True,
                "job_id": f"live-smoke:ocr:ocr-live-{index}",
                "provider_mode": "live",
                "prompt_ref": INVOICE_PROMPT_REF,
            }
            for index in range(5)
        ],
    },
    "bank_statement": {
        "artifact_path": "output/verification/bank-live-smoke-summary.json",
        "mode": "live",
        "pass_rate": 0.9,
        "sample_count": 10,
        "fail_samples": [
            {
                "sample_id": "bank-smoke-scanned-pdf",
                "module_hint": "ocr.bank_statement",
                "reason_code": "SCANNED_PDF_DETECTED",
                "prompt_ref": STATEMENT_PROMPT_REF,
            }
        ],
        "reason_codes": ["SCANNED_PDF_DETECTED"],
        "samples": [
            {
                "sample_id": f"bank-live-{index}",
                "sample_hash": f"sha256:bank-live-{index}",
                "tenant_id": "company_demo",
                "latency_ms": 900 + index,
                "reason_code": "",
                "verdict": "PASS",
                "business_result_generated": True,
                "job_id": f"live-smoke:bank_statement:bank-live-{index}",
                "provider_mode": "live",
                "prompt_ref": STATEMENT_PROMPT_REF,
            }
            for index in range(9)
        ]
        + [
            {
                "sample_id": "bank-smoke-scanned-pdf",
                "sample_hash": "sha256:bank-smoke-scanned-pdf",
                "tenant_id": "company_demo",
                "latency_ms": 950,
                "reason_code": "SCANNED_PDF_DETECTED",
                "verdict": "FAIL",
                "business_result_generated": False,
                "job_id": "live-smoke:bank_statement:bank-smoke-scanned-pdf",
                "provider_mode": "live",
                "prompt_ref": STATEMENT_PROMPT_REF,
            }
        ],
    },
}


def _invoice_sample(
    sample_id: str,
    *,
    status: str = "PASS",
    passed: bool = True,
    reason_codes: list[str] | None = None,
) -> dict[str, object]:
    return {
        "chain": "invoice",
        "sample_id": sample_id,
        "sample_type": "auto_confirm",
        "verification_status": status,
        "passed": passed,
        "reason_codes": [] if reason_codes is None else reason_codes,
        "prompt_ref": INVOICE_PROMPT_REF,
    }


def _statement_sample(
    sample_id: str,
    *,
    status: str = "PASS",
    passed: bool = True,
    reason_codes: list[str] | None = None,
) -> dict[str, object]:
    return {
        "chain": "statement",
        "sample_id": sample_id,
        "sample_type": "bank_statement",
        "verification_status": status,
        "passed": passed,
        "reason_codes": [] if reason_codes is None else reason_codes,
        "prompt_ref": STATEMENT_PROMPT_REF,
    }


def test_ingestion_release_gate_passes_when_thresholds_and_failure_samples_are_valid() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_passes_when_thresholds_and_failure_samples_are_valid
    固定本任务发布门禁的两条比率阈值和失败样本枚举契约。
    若失败通常说明 OCR/银行流水门禁被放宽，或失败样本缺少可定位字段。
    """
    samples = [
        *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
        *[_statement_sample(f"statement-pass-{index}") for index in range(9)],
        _statement_sample("statement-warn", status="WARN"),
    ]

    gate = build_ingestion_release_gate(
        {
            "samples": samples,
            "prompt_summary": {
                "prompt_cr": 1.0,
                "failing_sample_ids": [],
            },
            "prd09_intake": PRD09_JOB_COUNT_OK,
            "prd09_terminal_distribution": TERMINAL_DISTRIBUTION_OK,
            "live_smoke_evidence": LIVE_SMOKE_EVIDENCE_OK,
        }
    )

    assert gate["blocks_release"] is False
    assert [assertion["name"] for assertion in gate["hard_assertions"]] == [
        "ocr_auto_confirm_pass_rate",
        "bank_statement_pass_warn_rate",
        "failure_samples_enumerable",
        "prd09_downstream_job_count",
        "classification_reconciliation_terminal_distribution",
        "live_smoke_evidence_accepted",
    ]
    assert gate["rates"]["ocr_auto_confirm_pass_rate"] == pytest.approx(1.0)
    assert gate["rates"]["bank_statement_pass_warn_rate"] == pytest.approx(1.0)
    assert gate["rates"]["prompt_cr"] == pytest.approx(1.0)
    assert gate["thresholds"]["ocr_auto_confirm_pass_rate"] == OCR_AUTO_CONFIRM_PASS_RATE_THRESHOLD
    assert (
        gate["thresholds"]["bank_statement_pass_warn_rate"]
        == BANK_STATEMENT_PASS_WARN_RATE_THRESHOLD
    )
    assert gate["failure_samples"] == []
    assert gate["failing_sample_ids"] == []
    assert gate["counts"]["prd09_expected_downstream_job_count"] == 3
    assert gate["counts"]["prd09_produced_downstream_job_count"] == 3
    assert gate["counts"]["live_smoke_sample_count"] == 20


def test_ingestion_release_gate_distinguishes_prd09_business_readiness_categories() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_distinguishes_prd09_business_readiness_categories
    release gate 必须区分银行流水、未 approved 的 voucher 证据、已 approved 审批证据；
    OCR confirmed 但未 approved 的 voucher 不应被要求产生 PRD09 downstream job。
    """
    samples = [
        *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
        *[_statement_sample(f"statement-pass-{index}") for index in range(10)],
    ]

    gate = build_ingestion_release_gate(
        {
            "samples": samples,
            "prompt_summary": {"prompt_cr": 1.0, "failing_sample_ids": []},
            "prd09_intake": {
                "bank_statement": {
                    "eligible_sample_count": 2,
                    "produced_downstream_job_count": 2,
                },
                "voucher_without_approved_approval": {
                    "eligible_sample_count": 3,
                    "produced_downstream_job_count": 0,
                },
                "voucher_with_approved_approval": {
                    "eligible_sample_count": 1,
                    "produced_downstream_job_count": 1,
                },
            },
            "prd09_terminal_distribution": TERMINAL_DISTRIBUTION_OK,
            "live_smoke_evidence": LIVE_SMOKE_EVIDENCE_OK,
        }
    )

    assert gate["blocks_release"] is False
    assert "prd09_downstream_job_count_mismatch" not in gate["release_blocking_reasons"]
    assert gate["counts"]["prd09_bank_statement_eligible_sample_count"] == 2
    assert gate["counts"]["prd09_voucher_without_approved_approval_sample_count"] == 3
    assert gate["counts"]["prd09_voucher_without_approved_approval_downstream_job_count"] == 0
    assert gate["counts"]["prd09_voucher_with_approved_approval_sample_count"] == 1
    assert gate["counts"]["prd09_expected_downstream_job_count"] == 3
    assert gate["counts"]["prd09_produced_downstream_job_count"] == 3


def test_ingestion_release_gate_blocks_low_rates_and_keeps_failure_sample_details() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_blocks_low_rates_and_keeps_failure_sample_details
    确认低于 0.90 阈值时必须 FAIL，且失败样本必须带 module_hint/reason_code/prompt_ref。
    若失败通常说明 release gate 能被空泛 telemetry 或不可枚举失败样本绕过。
    """
    samples = [
        *[_invoice_sample(f"invoice-pass-{index}") for index in range(8)],
        _invoice_sample(
            "invoice-fail-core",
            status="FAIL",
            passed=False,
            reason_codes=["OCR_CORE_FIELDS_INSUFFICIENT"],
        ),
        _invoice_sample(
            "invoice-warn-legal",
            status="WARN",
            passed=False,
            reason_codes=["LEGAL_ELEMENT_RISK"],
        ),
        *[_statement_sample(f"statement-pass-{index}") for index in range(8)],
        _statement_sample(
            "statement-fail-scan",
            status="FAIL",
            passed=False,
            reason_codes=["SCANNED_PDF_DETECTED"],
        ),
        _statement_sample(
            "statement-fail-empty",
            status="FAIL",
            passed=False,
            reason_codes=["EMPTY_TRANSACTIONS"],
        ),
    ]

    gate = build_ingestion_release_gate(
        {
            "samples": samples,
            "prompt_summary": {
                "prompt_cr": 0.5,
                "failing_sample_ids": ["prompt-fail"],
            },
            "prd09_intake": PRD09_JOB_COUNT_OK,
            "prd09_terminal_distribution": TERMINAL_DISTRIBUTION_OK,
            "live_smoke_evidence": LIVE_SMOKE_EVIDENCE_OK,
        }
    )

    assert gate["blocks_release"] is True
    assert "ocr_auto_confirm_pass_rate_below_threshold" in gate["release_blocking_reasons"]
    assert "bank_statement_pass_warn_rate_below_threshold" in gate["release_blocking_reasons"]
    assert gate["rates"]["ocr_auto_confirm_pass_rate"] == pytest.approx(0.8)
    assert gate["rates"]["bank_statement_pass_warn_rate"] == pytest.approx(0.8)
    assert gate["failure_samples"] == [
        {
            "sample_id": "invoice-fail-core",
            "module_hint": "ocr.invoice",
            "reason_code": "OCR_CORE_FIELDS_INSUFFICIENT",
            "prompt_ref": INVOICE_PROMPT_REF,
        },
        {
            "sample_id": "invoice-warn-legal",
            "module_hint": "ocr.invoice",
            "reason_code": "LEGAL_ELEMENT_RISK",
            "prompt_ref": INVOICE_PROMPT_REF,
        },
        {
            "sample_id": "statement-fail-scan",
            "module_hint": "ocr.bank_statement",
            "reason_code": "SCANNED_PDF_DETECTED",
            "prompt_ref": STATEMENT_PROMPT_REF,
        },
        {
            "sample_id": "statement-fail-empty",
            "module_hint": "ocr.bank_statement",
            "reason_code": "EMPTY_TRANSACTIONS",
            "prompt_ref": STATEMENT_PROMPT_REF,
        },
    ]
    assert gate["failing_sample_ids"] == [
        "invoice-fail-core",
        "invoice-warn-legal",
        "prompt-fail",
        "statement-fail-empty",
        "statement-fail-scan",
    ]


def test_ingestion_release_gate_fails_closed_for_empty_fixture_or_telemetry_only_data() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_fails_closed_for_empty_fixture_or_telemetry_only_data
    确认没有 benchmark sample 时不能因为 telemetry 事件存在而通过发布门禁。
    若失败通常说明门禁把观测数据误当成回归样本真相源。
    """
    gate = build_ingestion_release_gate(
        {
            "samples": [],
            "telemetry_events": [
                {"event_type": "verification.completed", "verification_status": "PASS"}
            ],
        }
    )

    assert gate["blocks_release"] is True
    assert "ocr_auto_confirm_fixture_empty" in gate["release_blocking_reasons"]
    assert "bank_statement_fixture_empty" in gate["release_blocking_reasons"]
    assert "prd09_downstream_job_count_missing" in gate["release_blocking_reasons"]
    assert "prd09_terminal_distribution_missing" in gate["release_blocking_reasons"]


def test_ingestion_release_gate_blocks_unknown_prd09_terminal_states() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_blocks_unknown_prd09_terminal_states
    固定 PRD09 分类/对账 terminal distribution 白名单，避免 worker 新状态静默绕过发布门禁。
    """
    samples = [
        *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
        *[_statement_sample(f"statement-pass-{index}") for index in range(10)],
    ]

    gate = build_ingestion_release_gate(
        {
            "samples": samples,
            "prompt_summary": {"prompt_cr": 1.0, "failing_sample_ids": []},
            "prd09_intake": PRD09_JOB_COUNT_OK,
            "prd09_terminal_distribution": {
                "classification": {"succeeded": 1, "running": 1},
                "reconciliation": {"succeeded": 1},
            },
            "live_smoke_evidence": LIVE_SMOKE_EVIDENCE_OK,
        }
    )

    assert gate["blocks_release"] is True
    assert "prd09_terminal_distribution_invalid_state" in gate["release_blocking_reasons"]
    terminal_assertion = next(
        assertion
        for assertion in gate["hard_assertions"]
        if assertion["name"] == "classification_reconciliation_terminal_distribution"
    )
    assert terminal_assertion["passed"] is False
    assert terminal_assertion["actual"] == {"invalid_states": ["running"]}


def test_ingestion_release_gate_rejects_unenumerable_failure_samples() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_rejects_unenumerable_failure_samples
    确认失败样本没有 reason_code 时必须阻断发布。
    若失败通常说明低质量失败列表无法定位到 module_hint/reason_code。
    """
    gate = build_ingestion_release_gate(
        {
            "samples": [
                _invoice_sample("invoice-pass"),
                _invoice_sample("invoice-fail-without-code", status="FAIL", passed=False),
                _statement_sample("statement-pass"),
            ],
            "prd09_intake": PRD09_JOB_COUNT_OK,
        }
    )

    assert gate["blocks_release"] is True
    assert "failure_sample_reason_code_missing" in gate["release_blocking_reasons"]


def test_ingestion_release_gate_rejects_failure_samples_without_prompt_ref() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_rejects_failure_samples_without_prompt_ref
    确认失败样本没有 prompt_ref 时必须阻断发布，避免无法定位到对应 prompt 契约。
    若失败通常说明 release gate 的失败样本诊断字段不完整。
    """
    sample_without_prompt_ref = _invoice_sample(
        "invoice-fail-without-prompt-ref",
        status="FAIL",
        passed=False,
        reason_codes=["OCR_CORE_FIELDS_INSUFFICIENT"],
    )
    sample_without_prompt_ref.pop("prompt_ref")

    gate = build_ingestion_release_gate(
        {
            "samples": [
                _invoice_sample("invoice-pass"),
                sample_without_prompt_ref,
                _statement_sample("statement-pass"),
            ],
            "prd09_intake": PRD09_JOB_COUNT_OK,
        }
    )

    assert gate["blocks_release"] is True
    assert "failure_sample_prompt_ref_missing" in gate["release_blocking_reasons"]


def test_ingestion_release_gate_fails_closed_without_prd09_downstream_summary() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_fails_closed_without_prd09_downstream_summary
    确认缺少 PRD09 三类业务证据时必须阻断发布。
    若失败通常说明审批 approved 前后是否能进入 09 的证据被 telemetry 空洞掩盖。
    """
    samples = [
        *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
        *[_statement_sample(f"statement-pass-{index}") for index in range(10)],
    ]

    gate = build_ingestion_release_gate({"samples": samples})

    assert gate["blocks_release"] is True
    assert "prd09_downstream_job_count_missing" in gate["release_blocking_reasons"]
    assert gate["counts"]["prd09_bank_statement_eligible_sample_count"] == 0
    assert gate["counts"]["prd09_voucher_without_approved_approval_sample_count"] == 0
    assert gate["counts"]["prd09_voucher_with_approved_approval_sample_count"] == 0
    assert gate["counts"]["prd09_expected_downstream_job_count"] == 0
    assert gate["counts"]["prd09_produced_downstream_job_count"] == 0


def test_ingestion_release_gate_blocks_prd09_downstream_job_count_mismatch() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_blocks_prd09_downstream_job_count_mismatch
    确认可进入 09 的银行流水或 approved 审批样本少产出 job 时必须阻断发布。
    若失败通常说明 release gate 允许业务已就绪样本静默断在 PRD09 intake 前后。
    """
    samples = [
        *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
        *[_statement_sample(f"statement-pass-{index}") for index in range(10)],
    ]

    gate = build_ingestion_release_gate(
        {
            "samples": samples,
            "prd09_intake": {
                "bank_statement": {
                    "eligible_sample_count": 2,
                    "produced_downstream_job_count": 1,
                },
                "voucher_without_approved_approval": {
                    "eligible_sample_count": 1,
                    "produced_downstream_job_count": 0,
                },
                "voucher_with_approved_approval": {
                    "eligible_sample_count": 1,
                    "produced_downstream_job_count": 1,
                },
            },
        }
    )

    assert gate["blocks_release"] is True
    assert "prd09_downstream_job_count_mismatch" in gate["release_blocking_reasons"]
    assert gate["counts"]["prd09_expected_downstream_job_count"] == 3
    assert gate["counts"]["prd09_produced_downstream_job_count"] == 2


def test_ingestion_release_gate_blocks_unapproved_voucher_prd09_jobs() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_blocks_unapproved_voucher_prd09_jobs
    confirmed voucher 在报销/支付审批 approved 前不允许产生 PRD09 downstream job。
    若失败通常说明发布门禁无法捕捉未审批凭证误入 09 的回归。
    """
    samples = [
        *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
        *[_statement_sample(f"statement-pass-{index}") for index in range(10)],
    ]

    gate = build_ingestion_release_gate(
        {
            "samples": samples,
            "prd09_intake": {
                "bank_statement": {
                    "eligible_sample_count": 2,
                    "produced_downstream_job_count": 2,
                },
                "voucher_without_approved_approval": {
                    "eligible_sample_count": 1,
                    "produced_downstream_job_count": 1,
                },
                "voucher_with_approved_approval": {
                    "eligible_sample_count": 1,
                    "produced_downstream_job_count": 1,
                },
            },
        }
    )

    assert gate["blocks_release"] is True
    assert "prd09_unapproved_voucher_downstream_job_unexpected" in gate[
        "release_blocking_reasons"
    ]
    assert "prd09_downstream_job_count_mismatch" in gate["release_blocking_reasons"]
    assert gate["counts"]["prd09_voucher_without_approved_approval_downstream_job_count"] == 1


@pytest.mark.parametrize(
    "failing_id_summary",
    [
        {"failing_sample_ids": ["ghost-fail"]},
        {"prompt_summary": {"prompt_cr": 1.0, "failing_sample_ids": ["ghost-fail"]}},
    ],
)
def test_ingestion_release_gate_rejects_failing_ids_without_sample_details(
    failing_id_summary: dict[str, object],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_rejects_failing_ids_without_sample_details
    确认 runner 或 prompt summary 报出的失败 ID 没有 sample 详情时必须 fail-closed。
    若失败通常说明 failure_samples_enumerable 可以被孤立 failing id 绕过。
    """
    samples = [
        *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
        *[_statement_sample(f"statement-pass-{index}") for index in range(10)],
    ]

    gate = build_ingestion_release_gate(
        {
            "samples": samples,
            "prd09_intake": PRD09_JOB_COUNT_OK,
            "live_smoke_evidence": LIVE_SMOKE_EVIDENCE_OK,
            **failing_id_summary,
        }
    )
    assertion_by_name = {item["name"]: item for item in gate["hard_assertions"]}

    assert gate["blocks_release"] is True
    assert "failure_sample_unenumerable" in gate["release_blocking_reasons"]
    assert gate["failing_sample_ids"] == ["ghost-fail"]
    assert gate["failure_samples"] == []
    assert assertion_by_name["failure_samples_enumerable"]["passed"] is False


def test_ingestion_release_gate_uses_runner_failing_ids_not_expected_fail_statuses() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_uses_runner_failing_ids_not_expected_fail_statuses
    确认 release gate 的 failing_sample_ids 来自 runner summary，而不是把预期 FAIL
    的 fail-closed fixture 误判成 benchmark regression。
    若失败通常说明发布门禁会把合法负样本误报为失败样本。
    """
    samples: list[dict[str, object]] = [
        {
            "chain": "invoice",
            "sample_id": "invoice-auto-pass",
            "owner": "finance-platform",
            "trigger_tags": ["release"],
            "sample_type": "auto_confirm",
            "verification_status": "PASS",
            "required_action_type": None,
            "failure_type": None,
            "reason_codes": [],
            "prompt_ref": INVOICE_PROMPT_REF,
            "passed": True,
            "mismatches": [],
        },
        *[
            {
                "chain": "statement",
                "sample_id": f"statement-pass-{index}",
                "owner": "finance-platform",
                "trigger_tags": ["release"],
                "sample_type": "statement_normal",
                "verification_status": "PASS",
                "required_action_type": None,
                "failure_type": None,
                "reason_codes": [],
                "prompt_ref": STATEMENT_PROMPT_REF,
                "passed": True,
                "mismatches": [],
            }
            for index in range(9)
        ],
        {
            "chain": "statement",
            "sample_id": "statement-expected-scan-fail",
            "owner": "finance-platform",
            "trigger_tags": ["release"],
            "sample_type": "statement_fail_scanned_pdf",
            "verification_status": "FAIL",
            "required_action_type": "mark_invalid",
            "failure_type": "unsupported_scanned_pdf",
            "reason_codes": ["SCANNED_PDF_DETECTED"],
            "prompt_ref": STATEMENT_PROMPT_REF,
            "passed": True,
            "mismatches": [],
        },
    ]
    report = build_ocr_offline_regression_report(samples)

    assert {sample["prompt_ref"] for sample in report["samples"]} == {
        INVOICE_PROMPT_REF,
        STATEMENT_PROMPT_REF,
    }
    gate = build_ingestion_release_gate(
        {
            **report,
            "prompt_summary": {
                "prompt_cr": 1.0,
                "failing_sample_ids": [],
            },
            "prd09_intake": PRD09_JOB_COUNT_OK,
            "prd09_terminal_distribution": TERMINAL_DISTRIBUTION_OK,
            "live_smoke_evidence": LIVE_SMOKE_EVIDENCE_OK,
        }
    )

    assert report["failing_sample_ids"] == []
    assert gate["failing_sample_ids"] == []
    assert gate["failure_samples"] == []
    assert gate["rates"]["bank_statement_pass_warn_rate"] == pytest.approx(0.9)


def test_ocr_benchmark_keeps_approval_intent_sample_types_separate() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_benchmark_keeps_approval_intent_sample_types_separate
    OCR benchmark 必须把审批意图 PASS/WARN/FAIL、无审批意图和已 approved 凭证样本分桶。
    若失败通常说明 release 证据又退回到“invoice auto_confirm”单一桶，无法定位审批卡门禁回归。
    """
    samples: list[dict[str, object]] = [
        {
            "chain": "statement",
            "sample_id": "bank-statement-pass",
            "owner": "finance-platform",
            "trigger_tags": ["release", "prd09"],
            "sample_type": "bank_statement",
            "verification_status": "PASS",
            "required_action_type": None,
            "failure_type": None,
            "reason_codes": [],
            "prompt_ref": STATEMENT_PROMPT_REF,
            "passed": True,
            "mismatches": [],
        },
        {
            "chain": "invoice",
            "sample_id": "voucher-approval-intent-pass",
            "owner": "finance-platform",
            "trigger_tags": ["release", "approval_intent"],
            "sample_type": "voucher_approval_intent_pass",
            "verification_status": "PASS",
            "required_action_type": None,
            "failure_type": None,
            "reason_codes": [],
            "prompt_ref": INVOICE_PROMPT_REF,
            "passed": True,
            "mismatches": [],
        },
        {
            "chain": "invoice",
            "sample_id": "voucher-approval-intent-warn",
            "owner": "finance-platform",
            "trigger_tags": ["release", "approval_intent"],
            "sample_type": "voucher_approval_intent_warn",
            "verification_status": "WARN",
            "required_action_type": "confirm_fields",
            "failure_type": "review_required",
            "reason_codes": ["LEGAL_ELEMENT_RISK"],
            "prompt_ref": INVOICE_PROMPT_REF,
            "passed": True,
            "mismatches": [],
        },
        {
            "chain": "invoice",
            "sample_id": "voucher-approval-intent-fail",
            "owner": "finance-platform",
            "trigger_tags": ["release", "approval_intent"],
            "sample_type": "voucher_approval_intent_fail",
            "verification_status": "FAIL",
            "required_action_type": "upload_missing_file",
            "failure_type": "unusable_voucher",
            "reason_codes": ["OCR_CORE_FIELDS_INSUFFICIENT"],
            "prompt_ref": INVOICE_PROMPT_REF,
            "passed": True,
            "mismatches": [],
        },
        {
            "chain": "invoice",
            "sample_id": "voucher-without-approval-intent",
            "owner": "finance-platform",
            "trigger_tags": ["release", "prd09"],
            "sample_type": "voucher_without_approval_intent",
            "verification_status": "PASS",
            "required_action_type": None,
            "failure_type": None,
            "reason_codes": [],
            "prompt_ref": INVOICE_PROMPT_REF,
            "passed": True,
            "mismatches": [],
        },
        {
            "chain": "invoice",
            "sample_id": "voucher-with-approved-approval",
            "owner": "finance-platform",
            "trigger_tags": ["release", "prd09"],
            "sample_type": "voucher_with_approved_approval",
            "verification_status": "PASS",
            "required_action_type": None,
            "failure_type": None,
            "reason_codes": [],
            "prompt_ref": INVOICE_PROMPT_REF,
            "passed": True,
            "mismatches": [],
        },
    ]

    report = build_ocr_offline_regression_report(samples)

    assert report["blocks_release"] is False
    assert report["chain_counts"] == {"invoice": 5, "statement": 1}
    assert report["sample_type_counts"] == {
        "bank_statement": 1,
        "voucher_approval_intent_fail": 1,
        "voucher_approval_intent_pass": 1,
        "voucher_approval_intent_warn": 1,
        "voucher_with_approved_approval": 1,
        "voucher_without_approval_intent": 1,
    }
    assert report["verification_status_counts"] == {"FAIL": 1, "PASS": 4, "WARN": 1}
    assert report["failing_sample_ids"] == []


def test_ingestion_release_gate_blocks_missing_live_smoke_evidence() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_blocks_missing_live_smoke_evidence
    固定第六条 release gate：没有 live smoke summary 机器证据时必须 fail-closed。
    """
    samples = [
        *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
        *[_statement_sample(f"statement-pass-{index}") for index in range(10)],
    ]

    gate = build_ingestion_release_gate(
        {
            "samples": samples,
            "prd09_intake": PRD09_JOB_COUNT_OK,
            "prd09_terminal_distribution": TERMINAL_DISTRIBUTION_OK,
            "live_smoke_evidence": {},
        }
    )

    assert gate["blocks_release"] is True
    assert "live_smoke_evidence_missing" in gate["release_blocking_reasons"]
    assert gate["hard_assertions"][-1]["name"] == "live_smoke_evidence_accepted"
    assert gate["hard_assertions"][-1]["passed"] is False


def test_ingestion_release_gate_reads_archived_live_smoke_evidence_by_default() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_reads_archived_live_smoke_evidence_by_default
    release gate 入口必须主动读取 20260419-12 live summary，而不是依赖调用方手工注入。
    """
    samples = [
        *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
        *[_statement_sample(f"statement-pass-{index}") for index in range(10)],
    ]

    gate = build_ingestion_release_gate(
        {
            "samples": samples,
            "prd09_intake": PRD09_JOB_COUNT_OK,
            "prd09_terminal_distribution": TERMINAL_DISTRIBUTION_OK,
        }
    )

    assert gate["blocks_release"] is True
    assert "live_smoke_evidence_not_live" in gate["release_blocking_reasons"]
    assert "live_smoke_evidence_pass_rate_below_threshold" in gate["release_blocking_reasons"]
    assert gate["hard_assertions"][-1]["name"] == "live_smoke_evidence_accepted"
    assert gate["hard_assertions"][-1]["actual"]["invoice"]["sample_count"] == 5
    assert gate["hard_assertions"][-1]["actual"]["ocr"]["sample_count"] == 5
    assert gate["hard_assertions"][-1]["actual"]["bank_statement"]["sample_count"] == 4


def test_ingestion_release_gate_requires_three_live_samples_per_chain() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_requires_three_live_samples_per_chain
    bank / invoice / ocr 三个 release 证据类别都必须至少有 3 条样本。
    """
    low_sample_evidence = {
        **LIVE_SMOKE_EVIDENCE_OK,
        "ocr": {
            **LIVE_SMOKE_EVIDENCE_OK["ocr"],
            "sample_count": 2,
            "samples": LIVE_SMOKE_EVIDENCE_OK["ocr"]["samples"][:2],
        },
    }

    gate = build_ingestion_release_gate(
        {
            "samples": [
                *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
                *[_statement_sample(f"statement-pass-{index}") for index in range(10)],
            ],
            "prd09_intake": PRD09_JOB_COUNT_OK,
            "prd09_terminal_distribution": TERMINAL_DISTRIBUTION_OK,
            "live_smoke_evidence": low_sample_evidence,
        }
    )

    assert gate["blocks_release"] is True
    assert "live_smoke_sample_count_below_minimum" in gate["release_blocking_reasons"]


def test_ingestion_release_gate_blocks_provider_fatal_live_sample_failures() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_blocks_provider_fatal_live_sample_failures
    provider quota/auth/invalid response 失败不能被 pass_rate 聚合掩盖。
    """
    fatal_evidence = {
        **LIVE_SMOKE_EVIDENCE_OK,
        "invoice": {
            **LIVE_SMOKE_EVIDENCE_OK["invoice"],
            "samples": [
                *LIVE_SMOKE_EVIDENCE_OK["invoice"]["samples"][:4],
                {
                    "sample_id": "invoice-provider-invalid",
                    "sample_hash": "sha256:invoice-provider-invalid",
                    "tenant_id": "company_demo",
                    "latency_ms": 1100,
                    "reason_code": "invalid_provider_response",
                    "verdict": "FAIL",
                    "business_result_generated": False,
                    "job_id": "live-smoke:invoice:invoice-provider-invalid",
                    "provider_mode": "live",
                    "prompt_ref": INVOICE_PROMPT_REF,
                },
            ],
        },
    }

    gate = build_ingestion_release_gate(
        {
            "samples": [
                *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
                *[_statement_sample(f"statement-pass-{index}") for index in range(10)],
            ],
            "prd09_intake": PRD09_JOB_COUNT_OK,
            "prd09_terminal_distribution": TERMINAL_DISTRIBUTION_OK,
            "live_smoke_evidence": fatal_evidence,
        }
    )

    assert gate["blocks_release"] is True
    assert "live_smoke_provider_fatal_failure" in gate["release_blocking_reasons"]


def test_ingestion_release_gate_blocks_fake_live_smoke_evidence() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_blocks_fake_live_smoke_evidence
    防止 CI 默认 fake smoke 或历史 fake artifact 被误当作 live 发布证据。
    """
    fake_evidence = {
        **LIVE_SMOKE_EVIDENCE_OK,
        "invoice": {**LIVE_SMOKE_EVIDENCE_OK["invoice"], "mode": "fake"},
    }

    gate = build_ingestion_release_gate(
        {
            "samples": [
                *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
                *[_statement_sample(f"statement-pass-{index}") for index in range(10)],
            ],
            "prd09_intake": PRD09_JOB_COUNT_OK,
            "prd09_terminal_distribution": TERMINAL_DISTRIBUTION_OK,
            "live_smoke_evidence": fake_evidence,
        }
    )

    assert gate["blocks_release"] is True
    assert "live_smoke_evidence_not_live" in gate["release_blocking_reasons"]


def test_ingestion_release_gate_blocks_low_live_smoke_pass_rate() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_blocks_low_live_smoke_pass_rate
    live smoke summary pass_rate 低于对应阈值时必须阻断发布。
    """
    low_evidence = {
        **LIVE_SMOKE_EVIDENCE_OK,
        "bank_statement": {
            **LIVE_SMOKE_EVIDENCE_OK["bank_statement"],
            "pass_rate": 0.5,
        },
    }

    gate = build_ingestion_release_gate(
        {
            "samples": [
                *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
                *[_statement_sample(f"statement-pass-{index}") for index in range(10)],
            ],
            "prd09_intake": PRD09_JOB_COUNT_OK,
            "prd09_terminal_distribution": TERMINAL_DISTRIBUTION_OK,
            "live_smoke_evidence": low_evidence,
        }
    )

    assert gate["blocks_release"] is True
    assert "live_smoke_evidence_pass_rate_below_threshold" in gate[
        "release_blocking_reasons"
    ]


def test_ingestion_release_gate_exposes_structured_live_smoke_blockers() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_release_gate_exposes_structured_live_smoke_blockers
    PRD09 三类 live smoke blocker 必须在保留旧 reason code 的同时给出结构化收口信息。
    """
    blocked_evidence = {
        **LIVE_SMOKE_EVIDENCE_OK,
        "invoice": {
            **LIVE_SMOKE_EVIDENCE_OK["invoice"],
            "mode": "fake",
            "pass_rate": 0.2,
            "samples": [
                {
                    "sample_id": "invoice-missing-required-fields",
                    "provider_mode": "fake",
                    "verdict": "FAIL",
                }
            ],
        },
    }

    gate = build_ingestion_release_gate(
        {
            "samples": [
                *[_invoice_sample(f"invoice-pass-{index}") for index in range(10)],
                *[_statement_sample(f"statement-pass-{index}") for index in range(10)],
            ],
            "prd09_intake": PRD09_JOB_COUNT_OK,
            "prd09_terminal_distribution": TERMINAL_DISTRIBUTION_OK,
            "live_smoke_evidence": blocked_evidence,
        }
    )

    assert {
        "live_smoke_evidence_not_live",
        "live_smoke_evidence_pass_rate_below_threshold",
        "live_smoke_sample_required_field_missing",
    } <= set(gate["release_blocking_reasons"])
    blockers_by_code = {
        blocker["reason_code"]: blocker
        for blocker in gate["structured_blockers"]
    }
    assert blockers_by_code["live_smoke_evidence_not_live"]["blocker_type"] == "live_mode"
    assert blockers_by_code["live_smoke_evidence_pass_rate_below_threshold"][
        "blocker_type"
    ] == "quality_threshold"
    assert blockers_by_code["live_smoke_sample_required_field_missing"][
        "required_fields"
    ] == [
        "sample_hash",
        "tenant_id",
        "latency_ms",
        "reason_code",
        "verdict",
        "business_result_generated",
        "job_id",
    ]
    assert blockers_by_code["live_smoke_evidence_not_live"]["required_actions"] == [
        "request_provider_api_key",
        "bind_ci_or_local_secret",
        "rerun_live_smoke_command",
    ]


def test_bank_statement_ocr_fallback_archive_imports_are_diagnostic_only() -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_statement_ocr_fallback_archive_imports_are_diagnostic_only
    确认归档后 production 路径和非 diagnostic 测试路径都不再 import 旧 fallback module。
    若失败通常说明扫描 PDF fallback 死代码仍可能从旧路径回到生产链路。
    """
    repo_root = Path(__file__).resolve().parents[3]
    archive_import = "keeya_skills.ingestion." + "_archive." + "bank_statement_ocr_fallback"
    archive_package_import = "keeya_skills.ingestion." + "_archive"
    diagnostic_paths = {
        Path("backend/tests/skills/ingestion/test_bank_statement_ocr_fallback.py"),
    }
    scanned_roots = [
        repo_root / "backend" / "skills" / "src",
        repo_root / "backend" / "api" / "src",
        repo_root / "backend" / "worker" / "src",
        repo_root / "backend" / "tests",
    ]
    offenders: list[str] = []
    for root in scanned_roots:
        for path in root.rglob("*.py"):
            if "_archive" in path.parts:
                continue
            relative_path = path.relative_to(repo_root)
            if relative_path in diagnostic_paths:
                continue
            text = path.read_text(encoding="utf-8")
            if archive_import in text or archive_package_import in text:
                offenders.append(str(relative_path))

    assert offenders == []
