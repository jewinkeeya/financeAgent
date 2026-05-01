"""聊天结果 preview 的银行流水渲染契约测试。"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine

from keeya_api.application.chat_result_renderer import render_chat_result_preview
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.bank_statement_task.tables import (
    bank_statement_parse_records,
    record_metadata,
)
from keeya_api.infra.database import reset_engine_cache
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)
from migrations.schema import companies, job_check_results, job_items, jobs, metadata

NOW = datetime(2026, 4, 17, 10, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def renderer_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """为每个 renderer 测试准备隔离数据库，覆盖 company-scoped 读取边界。"""

    database_url = f"sqlite:///{tmp_path / 'chat_result_renderer_bank.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    record_metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            companies.insert(),
            [
                {"id": "company_demo", "name": "Demo Company"},
                {"id": "company_other", "name": "Other Company"},
            ],
        )
    engine.dispose()

    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    yield
    reset_engine_cache()


def test_bank_pass_preview_outputs_period_counts_totals_and_summary() -> None:
    _seed_bank_job(
        job_id="job_bank_pass",
        status="succeeded",
        verification_status="PASS",
        rows=[
            {"transaction_date": "2026-03-10", "amount": "-120.50", "currency": "EUR"},
            {"transaction_date": "2026-03-11", "amount": "180.00", "currency": "EUR"},
            {"transaction_date": "2026-03-12", "amount": "-30.00", "currency": "EUR"},
        ],
        source_file_json={
            "detected_format": "csv",
            "file_name": "fr_bank_statement_demo.csv",
            "mime_type": "text/csv",
            "bank_brand": "BNP Paribas",
        },
        checker_status="PASS",
        reason_codes=[],
        summary="parsed 3 rows",
    )

    result = render_chat_result_preview(
        job_id="job_bank_pass",
        job_type="bank_statement_parse",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload == {
        "status": "completed",
        "task_state": "succeeded",
        "verification_status": "PASS",
        "business_trustworthy": False,
        "period_start": "2026-03-10",
        "period_end": "2026-03-12",
        "row_count": 3,
        "total_debit": "150.50",
        "total_credit": "180.00",
        "bank_brand": "BNP Paribas",
        "format": "CSV",
    }
    assert result.summary_text is not None
    assert "2026-03-10" in result.summary_text
    assert "2026-03-12" in result.summary_text
    assert "3" in result.summary_text
    assert "150.50" in result.summary_text
    assert "180.00" in result.summary_text
    assert "已识别该银行流水" in result.summary_text
    assert "当前结果仅供复核，不作为最终财务结论" in result.summary_text


def test_bank_pass_preview_reads_persisted_booked_at_and_marks_prd09_intake() -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_pass_preview_reads_persisted_booked_at_and_marks_prd09_intake
    已落库的银行流水候选行使用 `booked_at`/`amount_minor` 形状；Main Chat preview
    必须沿用正式存储形状计算期间，并在 PRD09 source-intake job 已创建时停止输出
    “未进入 PRD09”的保守文案。
    """

    _seed_bank_job(
        job_id="job_bank_booked_at",
        status="succeeded",
        verification_status="PASS",
        rows=[
            {"booked_at": "2020-01-01", "amount_minor": -7039, "currency": "EUR"},
            {"booked_at": "2020-01-31T00:00:00+00:00", "amount_minor": 7000, "currency": "EUR"},
        ],
        source_file_json={
            "detected_format": "pdf",
            "file_name": "statement 01.01.2020-31.01.2020.pdf",
            "mime_type": "application/pdf",
            "bank_brand": "Citadele",
        },
        checker_status="PASS",
        reason_codes=[],
        summary="parsed 2 rows",
        formal_result={
            "status": "persisted",
            "transaction_ids": ["txn_debit", "txn_credit"],
            "persisted_at": "2026-04-23T10:00:00+00:00",
        },
        downstream_job_types=("classification", "reconciliation"),
    )

    result = render_chat_result_preview(
        job_id="job_bank_booked_at",
        job_type="bank_statement_parse",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload["period_start"] == "2020-01-01"
    assert result.payload["period_end"] == "2020-01-31"
    assert result.payload["row_count"] == 2
    assert result.payload["total_debit"] == "70.39"
    assert result.payload["total_credit"] == "70.00"
    assert result.payload["formal_result_status"] == "persisted"
    assert result.payload["prd09_intake_status"] == "created"
    assert result.payload["prd09_downstream_job_types"] == [
        "classification",
        "reconciliation",
    ]
    assert result.summary_text is not None
    assert "2020-01-01" in result.summary_text
    assert "2020-01-31" in result.summary_text
    assert "结果已保存，并已进入后续分类和对账流程" in result.summary_text
    assert "PRD09" not in result.summary_text


def test_bank_warn_preview_includes_warnings_and_business_fields() -> None:
    _seed_bank_job(
        job_id="job_bank_warn",
        status="succeeded",
        verification_status="WARN",
        rows=[
            {"transaction_date": "2026-03-10", "amount": "-20.00", "currency": "EUR"},
            {"transaction_date": "2026-03-11", "amount": "50.00", "currency": "EUR"},
        ],
        source_file_json={"detected_format": "ofx", "mime_type": "application/ofx"},
        checker_status="WARN",
        reason_codes=["BALANCE_DISCONTINUITY"],
        summary="Balance continuity could not be confirmed",
    )

    result = render_chat_result_preview(
        job_id="job_bank_warn",
        job_type="bank_statement_parse",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload["status"] == "completed"
    assert result.payload["verification_status"] == "WARN"
    assert result.payload["row_count"] == 2
    assert result.payload["total_debit"] == "20.00"
    assert result.payload["total_credit"] == "50.00"
    assert result.payload["format"] == "OFX"
    assert result.payload["business_trustworthy"] is False
    assert result.payload["warnings"] == [
        {"code": "BALANCE_DISCONTINUITY", "msg": "Balance continuity could not be confirmed"}
    ]
    assert result.summary_text is not None
    assert "BALANCE_DISCONTINUITY" in result.summary_text
    assert "请人工确认" in result.summary_text


def test_bank_failed_task_with_fail_status_does_not_return_in_progress() -> None:
    _seed_bank_job(
        job_id="job_bank_terminal_fail",
        status="failed",
        verification_status="FAIL",
        rows=[{"transaction_date": "2026-03-10", "amount": "999.00"}],
        source_file_json={"detected_format": "pdf", "bank_brand": "Should Not Leak"},
        checker_status="FAIL",
        reason_codes=["SCANNED_PDF_DETECTED"],
        summary="scanned PDF cannot be parsed as a bank statement",
    )

    result = render_chat_result_preview(
        job_id="job_bank_terminal_fail",
        job_type="bank_statement_parse",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload == {
        "status": "failed",
        "task_state": "failed",
        "verification_status": "FAIL",
        "business_trustworthy": False,
        "failure_reasons": [
            {
                "code": "SCANNED_PDF_DETECTED",
                "msg": "scanned PDF cannot be parsed as a bank statement",
            }
        ],
    }
    assert result.summary_text is not None
    assert "未生成业务结果" in result.summary_text
    assert "SCANNED_PDF_DETECTED" in result.summary_text


def test_bank_in_progress_preview_uses_control_fields_only() -> None:
    _seed_bank_job(
        job_id="job_bank_running",
        status="running",
        verification_status="pending",
        rows=[{"transaction_date": "2026-03-10", "amount": "999.00"}],
        source_file_json={"detected_format": "csv"},
        checker_status=None,
        reason_codes=[],
        summary=None,
    )

    result = render_chat_result_preview(
        job_id="job_bank_running",
        job_type="bank_statement_parse",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload == {
        "status": "in_progress",
        "task_state": "running",
        "verification_status": "pending",
        "business_trustworthy": False,
    }
    assert result.summary_text is None


def test_bank_cross_company_preview_denies_without_business_fields() -> None:
    _seed_bank_job(
        job_id="job_bank_other_company",
        company_id="company_other",
        source_file_id="file_statement_other",
        status="succeeded",
        verification_status="PASS",
        rows=[{"transaction_date": "2026-03-10", "amount": "999.00"}],
        source_file_json={"detected_format": "csv", "bank_brand": "Other Bank"},
        checker_status="PASS",
        reason_codes=[],
        summary="other company checker passed",
    )

    result = render_chat_result_preview(
        job_id="job_bank_other_company",
        job_type="bank_statement_parse",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload == {
        "status": "access_denied",
        "task_state": None,
        "verification_status": None,
        "business_trustworthy": False,
        "reason_code": "preview_unavailable",
    }


def _seed_bank_job(
    *,
    job_id: str,
    company_id: str = "company_demo",
    source_file_id: str = "file_statement_1",
    status: str,
    verification_status: str,
    rows: Sequence[Mapping[str, Any]],
    source_file_json: Mapping[str, Any],
    checker_status: str | None,
    reason_codes: list[str],
    summary: str | None,
    formal_result: Mapping[str, object] | None = None,
    downstream_job_types: Sequence[str] = (),
) -> None:
    engine = create_engine("sqlite:///" + _database_path())
    with engine.begin() as connection:
        connection.execute(
            jobs.insert().values(
                id=job_id,
                company_id=company_id,
                job_type="bank_statement_parse",
                source_channel="desktop",
                initiator_id="user_finance_1",
                business_ref_type="source_file",
                business_ref_id=source_file_id,
                task_state=status,
                verification_status=verification_status,
                job_version=1,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        connection.execute(
            job_items.insert().values(
                id=f"job_item_{job_id}_checker",
                job_id=job_id,
                item_key="run_checker",
                seq_no=1,
                task_state=status,
                job_version=1,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        connection.execute(
            bank_statement_parse_records.insert().values(
                id=f"record_{job_id}",
                company_id=company_id,
                source_file_id=source_file_id,
                job_id=job_id,
                source_file_json=dict(source_file_json),
                raw_rows_json=[],
                normalized_rows_json=[dict(row) for row in rows],
                checker_json=(
                    {"formal_result": dict(formal_result)}
                    if formal_result is not None
                    else {}
                ),
                prompt_runtime_json={},
                created_at=NOW,
                updated_at=NOW,
            )
        )
        if checker_status is not None:
            connection.execute(
                job_check_results.insert().values(
                    id=f"check_{job_id}",
                    job_id=job_id,
                    checker_name="bank_statement_parse_checker",
                    status=checker_status,
                    reason_code=reason_codes[0] if reason_codes else None,
                    summary=summary or "checker passed",
                    details_json={"reason_codes": reason_codes},
                    checked_version=1,
                    rule_version="bank_statement_parse_checker_v1",
                    checked_at=NOW + timedelta(minutes=1),
                    created_at=NOW + timedelta(minutes=1),
                )
            )
        for index, downstream_job_type in enumerate(downstream_job_types, start=1):
            business_ref_type = (
                "classification_source_file"
                if downstream_job_type == "classification"
                else "reconciliation_source_file"
            )
            connection.execute(
                jobs.insert().values(
                    id=f"job_{downstream_job_type}_{job_id}",
                    company_id=company_id,
                    job_type=downstream_job_type,
                    source_channel="system",
                    initiator_id="user_finance_1",
                    business_ref_type=business_ref_type,
                    business_ref_id=source_file_id,
                    task_state="queued",
                    verification_status="pending",
                    dedupe_key=f"test:{job_id}:{downstream_job_type}:{index}",
                    job_version=1,
                    created_at=NOW + timedelta(minutes=2, seconds=index),
                    updated_at=NOW + timedelta(minutes=2, seconds=index),
                )
            )
    engine.dispose()


def _database_path() -> str:
    import os

    url = os.environ["KEEYA_DATABASE_URL"]
    return url.removeprefix("sqlite:///")


def _auth_context(*, company_id: str) -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id=company_id,
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["task.view_self", "ocr.confirm"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("test:desktop:renderer", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )
