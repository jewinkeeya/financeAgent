from __future__ import annotations

import json
from pathlib import Path

import pytest

from keeya_worker.pipelines.ingestion_live_smoke_evidence import (
    BANK_LIVE_SMOKE_PATH,
    INVOICE_LIVE_SMOKE_PATH,
    build_live_smoke_evidence,
    normalize_live_smoke_summary,
)

INVOICE_PROMPT_REF = "backend/prompts/tasks/ingestion/parse_invoice_document.md"
STATEMENT_PROMPT_REF = "backend/prompts/tasks/ingestion/parse_bank_statement.md"


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_live_smoke_reader_normalizes_invoice_and_bank_summaries(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_live_smoke_reader_normalizes_invoice_and_bank_summaries
    读取 live smoke summary 时必须产出 release gate 可消费的
    pass_rate / fail_samples / reason_codes。
    """
    invoice_path = tmp_path / "invoice.json"
    bank_path = tmp_path / "bank.json"
    _write_json(
        invoice_path,
        {
            "mode": "live",
            "prompt_ref": INVOICE_PROMPT_REF,
            "fixtures": [
                {
                    "fixture": "invoice-1.png",
                    "sample_hash": "sha256:invoice-1",
                    "tenant_id": "company_demo",
                    "latency_ms": 1234,
                    "status": "succeeded",
                    "verdict": "PASS",
                    "provider": "gemini",
                    "provider_mode": "live",
                    "model_version": "gemini-live",
                    "prompt_ref": INVOICE_PROMPT_REF,
                    "reason_code": None,
                }
            ],
        },
    )
    _write_json(
        bank_path,
        {
            "prompt_ref": STATEMENT_PROMPT_REF,
            "mode": "live",
            "fixtures": [
                {
                    "source_file_id": "bank-ok",
                    "sample_hash": "sha256:bank-ok",
                    "tenant_id": "company_demo",
                    "latency_ms": 900,
                    "verification_status": "PASS",
                    "verdict": "PASS",
                    "provider_mode": "live",
                    "reason_codes": [],
                    "transaction_count": 3,
                },
                {
                    "source_file_id": "bank-scan",
                    "sample_hash": "sha256:bank-scan",
                    "tenant_id": "company_demo",
                    "latency_ms": 850,
                    "verification_status": "FAIL",
                    "verdict": "FAIL",
                    "provider_mode": "live",
                    "reason_codes": ["SCANNED_PDF_DETECTED"],
                    "transaction_count": 0,
                },
            ],
        },
    )

    evidence = build_live_smoke_evidence(invoice_path=invoice_path, bank_path=bank_path)

    assert evidence["invoice"]["pass_rate"] == pytest.approx(1.0)
    assert evidence["invoice"]["sample_count"] == 1
    assert evidence["ocr"]["sample_count"] == 1
    assert evidence["bank_statement"]["pass_rate"] == pytest.approx(0.5)
    assert evidence["bank_statement"]["samples"][0] == {
        "sample_id": "bank-ok",
        "sample_hash": "sha256:bank-ok",
        "tenant_id": "company_demo",
        "latency_ms": 900,
        "reason_code": "",
        "verdict": "PASS",
        "business_result_generated": True,
        "job_id": "live-smoke:bank_statement:bank-ok",
        "provider_mode": "live",
        "prompt_ref": STATEMENT_PROMPT_REF,
    }
    assert evidence["bank_statement"]["fail_samples"] == [
        {
            "sample_id": "bank-scan",
            "sample_hash": "sha256:bank-scan",
            "tenant_id": "company_demo",
            "module_hint": "ocr.bank_statement",
            "reason_code": "SCANNED_PDF_DETECTED",
            "provider_mode": "live",
            "prompt_ref": STATEMENT_PROMPT_REF,
        }
    ]


def test_live_smoke_reader_reports_missing_and_malformed_inputs(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_live_smoke_reader_reports_missing_and_malformed_inputs
    缺文件或 JSON 畸形必须转成结构化阻断原因，而不是让 release gate 静默通过。
    """
    missing = normalize_live_smoke_summary(
        chain="invoice",
        path=tmp_path / "missing.json",
        prompt_ref=INVOICE_PROMPT_REF,
    )
    malformed_path = tmp_path / "malformed.json"
    malformed_path.write_text("{not-json", encoding="utf-8")
    malformed = normalize_live_smoke_summary(
        chain="bank_statement",
        path=malformed_path,
        prompt_ref=STATEMENT_PROMPT_REF,
    )

    assert missing["reason_codes"] == ["live_smoke_summary_missing"]
    assert malformed["reason_codes"] == ["live_smoke_summary_malformed"]


def test_live_smoke_reader_blocks_samples_missing_ci_required_fields(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_live_smoke_reader_blocks_samples_missing_ci_required_fields
    PRD09 release gate 必须验证每条 live sample 的 hash、tenant、latency、verdict 与 reason。
    """
    invoice_path = tmp_path / "invoice.json"
    bank_path = tmp_path / "bank.json"
    _write_json(
        invoice_path,
        {
            "mode": "live",
            "prompt_ref": INVOICE_PROMPT_REF,
            "fixtures": [
                {
                    "fixture": "invoice-without-hash.png",
                    "status": "succeeded",
                    "provider_mode": "live",
                    "reason_code": None,
                }
            ],
        },
    )
    _write_json(
        bank_path,
        {
            "mode": "live",
            "prompt_ref": STATEMENT_PROMPT_REF,
            "fixtures": [
                {
                    "source_file_id": "bank-without-hash",
                    "verification_status": "PASS",
                    "provider_mode": "live",
                    "reason_codes": [],
                    "transaction_count": 3,
                }
            ],
        },
    )

    evidence = build_live_smoke_evidence(invoice_path=invoice_path, bank_path=bank_path)

    assert "live_smoke_sample_required_field_missing" in evidence["invoice"]["reason_codes"]
    assert "live_smoke_sample_required_field_missing" in evidence["bank_statement"]["reason_codes"]


def test_live_smoke_reader_tracks_archive_input_paths() -> None:
    """
    测试说明：
    测试场景标识：
    test_live_smoke_reader_tracks_archive_input_paths
    公开版不携带内部 verification 文档，默认输入证据应落在本地 output 目录。
    """
    assert str(INVOICE_LIVE_SMOKE_PATH).endswith(
        "output/verification/invoice-live-smoke-summary.json"
    )
    assert str(BANK_LIVE_SMOKE_PATH).endswith(
        "output/verification/bank-live-smoke-summary.json"
    )
