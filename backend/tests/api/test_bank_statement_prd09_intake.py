from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from keeya_api.infra.classification_task_store import (
    CLASSIFICATION_JOB_TYPE,
    RECONCILIATION_JOB_TYPE,
)
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.infra.prd09_intake_store import create_confirmed_bank_statement_prd09_intake
from migrations.schema import job_check_results, jobs
from tests.worker.test_bank_statement_worker_runtime import (
    _bootstrap_runtime_db,
    _read_fixture,
    _submit_parse_job,
)


def test_bank_statement_prd09_intake_blocks_unpersisted_candidate_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_statement_prd09_intake_blocks_unpersisted_candidate_snapshot
    确认 PRD09 intake helper 不会消费 source snapshot、raw rows 或 normalized rows。
    若失败通常说明未持久化银行流水候选可以旁路 checker/formal_result 进入 PRD09。
    """

    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    job_id = _submit_parse_job(
        source_file_id="file_worker_stmt_1",
        file_name="bank_statement.csv",
        mime_type="text/csv",
        file_text=_read_fixture("bank_statement_pass.csv"),
    )

    with get_engine().begin() as connection:
        result = create_confirmed_bank_statement_prd09_intake(
            connection,
            company_id="company_demo",
            source_file_id="file_worker_stmt_1",
            job_id=job_id,
        )
        downstream_jobs = (
            connection.execute(
                select(jobs).where(
                    jobs.c.business_ref_id == "file_worker_stmt_1",
                    jobs.c.job_type.in_([CLASSIFICATION_JOB_TYPE, RECONCILIATION_JOB_TYPE]),
                )
            )
            .mappings()
            .all()
        )

    assert result.accepted is False
    assert result.reason_code == "prd09_intake.bank_statement_unresolved_duplicate"
    assert result.downstream_job_ids == ()
    assert downstream_jobs == []


def test_scanned_bank_pdf_ocr_fallback_failure_does_not_create_prd09_intake(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """扫描银行 PDF 即使触发 OCR 兜底，兜底失败也不能进入 PRD09 intake。"""

    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_BANK_OCR_PROVIDER", "fake_success")
    reset_engine_cache()
    fallback_calls: list[dict[str, object]] = []

    def fake_fallback(**kwargs: object) -> object:
        fallback_calls.append(dict(kwargs))
        return SimpleNamespace(
            extracted_text=None,
            pages_processed=0,
            provider="fake_ocr",
            model="bank-statement-ocr-model",
            error_code="provider_timeout",
            trace={"provider": "gemini"},
        )

    monkeypatch.setattr(
        "keeya_skills.ingestion.bank_statement_service.run_ocr_on_scanned_pdf",
        fake_fallback,
        raising=False,
    )

    job_id = _submit_parse_job(
        source_file_id="file_worker_invalid_1",
        file_name="statement.pdf",
        mime_type="application/pdf",
        file_text=_read_fixture("bank_statement_scanned_pdf.txt"),
    )

    from keeya_worker.runtime.bank_statement import process_queued_bank_statement_job

    assert process_queued_bank_statement_job(job_id) is True

    with get_engine().begin() as connection:
        downstream_jobs = (
            connection.execute(
                select(jobs).where(
                    jobs.c.business_ref_id == "file_worker_invalid_1",
                    jobs.c.job_type.in_([CLASSIFICATION_JOB_TYPE, RECONCILIATION_JOB_TYPE]),
                )
            )
            .mappings()
            .all()
        )
        job_row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
        check_row = (
            connection.execute(
                select(job_check_results).where(job_check_results.c.job_id == job_id)
            )
            .mappings()
            .one()
        )

    assert job_row["verification_status"] == "FAIL"
    assert job_row["task_state"] == "requires_user_action"
    assert check_row["reason_code"] == "SCANNED_PDF_UNRECOGNIZED"
    assert len(fallback_calls) == 1
    assert downstream_jobs == []
