"""聊天结果 preview 的发票 OCR 渲染契约测试。"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine

from keeya_api.application.chat_result_renderer import render, render_chat_result_preview
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.database import reset_engine_cache
from keeya_api.infra.ocr_invoice_record_store import (
    metadata as ocr_invoice_record_metadata,
)
from keeya_api.infra.ocr_invoice_record_store import (
    ocr_invoice_records,
)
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
from migrations.schema import companies, job_check_results, jobs, metadata

NOW = datetime(2026, 4, 17, 10, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def renderer_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """为每个 renderer 测试准备隔离数据库，避免跨用例污染任务与 checker 事实。"""

    database_url = f"sqlite:///{tmp_path / 'chat_result_renderer_invoice.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    ocr_invoice_record_metadata.create_all(engine)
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


def test_invoice_pass_preview_outputs_core_fields_and_summary() -> None:
    _seed_invoice_job(
        job_id="job_invoice_pass",
        status="succeeded",
        verification_status="PASS",
        normalized_values={
            "supplier_name": "Aliyun France",
            "invoice_number": "INV-2026-03",
            "invoice_date": "2026-03-31",
            "amount_ht": "100.00",
            "tva_amount": "20.00",
            "amount_ttc": "120.00",
            "tva_rate": "20%",
            "currency": "EUR",
        },
        checker_status="PASS",
        reason_codes=[],
        summary="invoice checker passed",
    )

    result = render(
        job_id="job_invoice_pass",
        job_type="invoice_ocr",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload == {
        "status": "completed",
        "task_state": "succeeded",
        "verification_status": "PASS",
        "business_trustworthy": False,
        "vendor_name": "Aliyun France",
        "invoice_number": "INV-2026-03",
        "invoice_date": "2026-03-31",
        "amount_ht": "100.00",
        "amount_tva": "20.00",
        "amount_ttc": "120.00",
        "tva_rate": "20%",
        "currency": "EUR",
    }
    assert result.summary_text is not None
    assert "Aliyun France" in result.summary_text
    assert "2026-03-31" in result.summary_text
    assert "120.00 EUR" in result.summary_text
    assert "已识别证据" in result.summary_text
    assert "待复核" not in result.summary_text
    assert "checker" not in result.summary_text
    assert "人工复核" not in result.summary_text
    assert "Pending" not in result.summary_text


def test_invoice_pass_preview_formats_major_amount_and_excludes_minor_unit() -> None:
    """预览金额只展示 OCR major-unit，不能把 invoice_amount_minor 直接混入用户文案。"""

    _seed_invoice_job(
        job_id="job_invoice_major_amount",
        status="succeeded",
        verification_status="PASS",
        normalized_values={
            "supplier_name": None,
            "invoice_date": "2018-11-01",
            "amount_ttc": 820.0,
            "invoice_amount_minor": 82000,
            "currency": "EUR",
        },
        checker_status="PASS",
        reason_codes=[],
        summary="invoice checker passed",
    )

    result = render_chat_result_preview(
        job_id="job_invoice_major_amount",
        job_type="invoice_ocr",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload["vendor_name"] is None
    assert result.payload["amount_ttc"] == "820.00"
    assert result.summary_text is not None
    assert "供应商：—" in result.summary_text
    assert "820.00 EUR" in result.summary_text
    assert "82000" not in result.summary_text


def test_invoice_warn_preview_includes_warnings_and_business_fields() -> None:
    _seed_invoice_job(
        job_id="job_invoice_warn",
        status="succeeded",
        verification_status="WARN",
        normalized_values={
            "vendor_name": "Demo Supplier",
            "invoice_date": "2026-04-01",
            "amount_ht": "80.00",
            "amount_tva": "16.00",
            "amount_ttc": "96.00",
            "currency": "EUR",
        },
        checker_status="WARN",
        reason_codes=["SIRET_MISSING"],
        summary="SIRET is missing; finance review recommended",
    )

    result = render_chat_result_preview(
        job_id="job_invoice_warn",
        job_type="invoice_ocr",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload["status"] == "completed"
    assert result.payload["verification_status"] == "WARN"
    assert result.payload["vendor_name"] == "Demo Supplier"
    assert result.payload["amount_ttc"] == "96.00"
    assert result.payload["business_trustworthy"] is False
    assert result.payload["warnings"] == [
        {"code": "SIRET_MISSING", "msg": "SIRET is missing; finance review recommended"}
    ]
    assert result.summary_text is not None
    assert "SIRET_MISSING" in result.summary_text
    assert "请人工确认" in result.summary_text


def test_invoice_fail_preview_only_outputs_failure_reasons() -> None:
    _seed_invoice_job(
        job_id="job_invoice_fail",
        status="succeeded",
        verification_status="FAIL",
        normalized_values={
            "supplier_name": "Should Not Leak",
            "invoice_date": "2026-04-01",
            "amount_ttc": "120.00",
        },
        checker_status="FAIL",
        reason_codes=["AMOUNT_TRIANGLE_MISMATCH"],
        summary="HT plus TVA does not match TTC",
    )

    result = render_chat_result_preview(
        job_id="job_invoice_fail",
        job_type="invoice_ocr",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload == {
        "status": "failed",
        "task_state": "succeeded",
        "verification_status": "FAIL",
        "business_trustworthy": False,
        "business_result_generated": False,
        "primary_reason_code": "AMOUNT_TRIANGLE_MISMATCH",
        "required_action_type": "upload_missing_file",
        "failure_reasons": [
            {"code": "AMOUNT_TRIANGLE_MISMATCH", "msg": "HT plus TVA does not match TTC"}
        ],
    }
    assert result.summary_text is not None
    assert "未生成业务结果" in result.summary_text
    assert "AMOUNT_TRIANGLE_MISMATCH" in result.summary_text


def test_invoice_non_voucher_fail_preview_marks_no_business_result() -> None:
    _seed_invoice_job(
        job_id="job_invoice_non_voucher_fail",
        status="requires_user_action",
        verification_status="FAIL",
        normalized_values={
            "supplier_name": "Should Not Leak",
            "invoice_date": "2026-04-01",
            "amount_ttc": "120.00",
        },
        checker_status="FAIL",
        reason_codes=["NON_VOUCHER_DOCUMENT", "OCR_CORE_FIELDS_INSUFFICIENT"],
        summary="non formal document; core fields are missing",
    )

    result = render_chat_result_preview(
        job_id="job_invoice_non_voucher_fail",
        job_type="invoice_ocr",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload == {
        "status": "failed",
        "task_state": "requires_user_action",
        "verification_status": "FAIL",
        "business_trustworthy": False,
        "business_result_generated": False,
        "primary_reason_code": "NON_VOUCHER_DOCUMENT",
        "required_action_type": "mark_invalid",
        "failure_reasons": [
            {
                "code": "NON_VOUCHER_DOCUMENT",
                "msg": "non formal document; core fields are missing",
            },
            {
                "code": "OCR_CORE_FIELDS_INSUFFICIENT",
                "msg": "non formal document; core fields are missing",
            },
        ],
    }
    assert result.summary_text is not None
    assert "未生成业务结果" in result.summary_text
    assert "NON_VOUCHER_DOCUMENT" in result.summary_text
    assert "Should Not Leak" not in str(result.payload)


def test_invoice_failed_task_with_fail_status_does_not_return_in_progress() -> None:
    _seed_invoice_job(
        job_id="job_invoice_terminal_fail",
        status="failed",
        verification_status="FAIL",
        normalized_values={
            "supplier_name": "Should Not Leak",
            "invoice_date": "2026-04-01",
            "amount_ttc": "120.00",
        },
        checker_status="FAIL",
        reason_codes=["UNSUPPORTED_FORMAT"],
        summary="file format is not supported",
    )

    result = render_chat_result_preview(
        job_id="job_invoice_terminal_fail",
        job_type="invoice_ocr",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload == {
        "status": "failed",
        "task_state": "failed",
        "verification_status": "FAIL",
        "business_trustworthy": False,
        "business_result_generated": False,
        "primary_reason_code": "UNSUPPORTED_FORMAT",
        "required_action_type": "upload_missing_file",
        "failure_reasons": [{"code": "UNSUPPORTED_FORMAT", "msg": "file format is not supported"}],
    }
    assert result.summary_text is not None
    assert "未生成业务结果" in result.summary_text
    assert "UNSUPPORTED_FORMAT" in result.summary_text


def test_invoice_in_progress_preview_uses_control_fields_only() -> None:
    _seed_invoice_job(
        job_id="job_invoice_running",
        status="running",
        verification_status="pending",
        normalized_values={"supplier_name": "Should Not Leak"},
        checker_status=None,
        reason_codes=[],
        summary=None,
    )

    result = render_chat_result_preview(
        job_id="job_invoice_running",
        job_type="invoice_ocr",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload == {
        "status": "in_progress",
        "task_state": "running",
        "verification_status": "pending",
        "business_trustworthy": False,
    }
    assert result.summary_text is None


def test_invoice_cross_company_preview_denies_without_business_fields() -> None:
    _seed_invoice_job(
        job_id="job_invoice_other_company",
        company_id="company_other",
        source_file_id="file_invoice_other",
        status="succeeded",
        verification_status="PASS",
        normalized_values={
            "supplier_name": "Other Company Vendor",
            "invoice_date": "2026-04-01",
            "amount_ttc": "999.00",
        },
        checker_status="PASS",
        reason_codes=[],
        summary="other company checker passed",
    )

    result = render_chat_result_preview(
        job_id="job_invoice_other_company",
        job_type="invoice_ocr",
        auth_context=_auth_context(company_id="company_demo"),
    )

    assert result.payload == {
        "status": "access_denied",
        "task_state": None,
        "verification_status": None,
        "business_trustworthy": False,
        "reason_code": "preview_unavailable",
    }


def _seed_invoice_job(
    *,
    job_id: str,
    company_id: str = "company_demo",
    source_file_id: str = "file_invoice_1",
    status: str,
    verification_status: str,
    normalized_values: Mapping[str, Any],
    checker_status: str | None,
    reason_codes: list[str],
    summary: str | None,
) -> None:
    engine = create_engine("sqlite:///" + _database_path())
    with engine.begin() as connection:
        connection.execute(
            jobs.insert().values(
                id=job_id,
                company_id=company_id,
                job_type="invoice_ocr",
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
            ocr_invoice_records.insert().values(
                id=f"record_{job_id}",
                company_id=company_id,
                invoice_id=f"invoice_{job_id}",
                source_file_id=source_file_id,
                job_id=job_id,
                raw_values_json={},
                normalized_values_json=dict(normalized_values),
                confirmed_fields_json={},
                created_at=NOW,
                updated_at=NOW,
            )
        )
        if checker_status is not None:
            connection.execute(
                job_check_results.insert().values(
                    id=f"check_{job_id}",
                    job_id=job_id,
                    checker_name="invoice_parse_checker",
                    status=checker_status,
                    reason_code=reason_codes[0] if reason_codes else None,
                    summary=summary or "checker passed",
                    details_json={"reason_codes": reason_codes},
                    checked_version=1,
                    rule_version="invoice_parse_checker_v1",
                    checked_at=NOW + timedelta(minutes=1),
                    created_at=NOW + timedelta(minutes=1),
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
