from __future__ import annotations

from keeya_worker.pipelines.ingestion_release_gate import build_ingestion_release_gate


def test_prd09_release_gate_reads_archived_smoke_json_and_fails_schema_gaps() -> None:
    """
    测试说明：
    测试场景标识：
    test_prd09_release_gate_reads_archived_smoke_json_and_fails_schema_gaps
    API 侧 CI 必须读取 20260419-12 归档 JSON，并在样本字段不足时 fail-closed。
    """

    gate = build_ingestion_release_gate(
        {
            "samples": [
                {
                    "chain": "invoice",
                    "sample_id": f"invoice-pass-{index}",
                    "sample_type": "auto_confirm",
                    "verification_status": "PASS",
                    "passed": True,
                    "reason_codes": [],
                    "prompt_ref": "backend/prompts/tasks/ingestion/parse_invoice_document.md",
                }
                for index in range(10)
            ]
            + [
                {
                    "chain": "statement",
                    "sample_id": f"statement-pass-{index}",
                    "sample_type": "bank_statement",
                    "verification_status": "PASS",
                    "passed": True,
                    "reason_codes": [],
                    "prompt_ref": "backend/prompts/tasks/ingestion/parse_bank_statement.md",
                }
                for index in range(10)
            ],
            "prd09_intake": {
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
            },
            "prd09_terminal_distribution": {
                "classification": {"succeeded": 1},
                "reconciliation": {"succeeded": 1},
            },
        }
    )

    assert gate["blocks_release"] is True
    assert "live_smoke_sample_required_field_missing" in gate["release_blocking_reasons"]
    assert gate["counts"]["live_smoke_invoice_samples"] >= 3
    assert gate["counts"]["live_smoke_bank_statement_samples"] >= 3
    assert gate["counts"]["live_smoke_ocr_samples"] >= 3
