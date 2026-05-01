from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from keeya_api.app import app
from keeya_api.infra.database import get_engine, reset_engine_cache
from migrations.schema import (
    classifications,
    journal_entries,
    journal_lines,
    ledger_account_balances,
)
from tests.api.test_wave_d_posting import _seed_wave_d_runtime_db
from tests.reportTest.test_reporting_api import _verifier_pass_decision


@pytest.fixture(autouse=True)
def real_data_closed_loop_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database_url = _seed_wave_d_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(
        "keeya_api.application.reporting.verifier_sync_gate.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
    reset_engine_cache()
    yield
    reset_engine_cache()


def test_real_ofx_to_posting_run_and_report_finalize_closed_loop() -> None:
    """
    测试说明：
    测试场景标识：
    test_real_ofx_to_posting_run_and_report_finalize_closed_loop
    脱敏 OFX 样本必须通过正式 posting run 生成 journal/ledger，再被报表定稿消费。
    """
    _assert_real_ledger_fixture_readme()
    client = TestClient(app)

    prepare = client.post(
        "/api/posting/prepare",
        headers=_finance_headers(),
        json={"company_id": "company_demo", "approval_ticket_id": "approval_ticket_1"},
    )
    assert prepare.status_code == 200
    assert prepare.json()["skipped_reason_codes"] == []

    run = client.post(
        "/api/posting/run",
        headers=_finance_headers(),
        json={"company_id": "company_demo", "approval_ticket_id": "approval_ticket_1"},
    )
    assert run.status_code == 200
    run_payload = run.json()
    assert run_payload["posted_entry_ids"]
    with get_engine().begin() as connection:
        assert connection.execute(select(journal_entries)).mappings().all()
        assert connection.execute(select(journal_lines)).mappings().all()
        assert connection.execute(select(ledger_account_balances)).mappings().all()

    report = client.post(
        "/api/reports/generate",
        headers=_finance_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
            "requested_template": "auto",
            "report_family": "operating",
            "strict_mode": False,
            "finalize": True,
        },
    )
    assert report.status_code == 200
    assert report.json()["status"] == "generated"


def test_real_chain_blocker_marks_no_business_result_and_blocks_report_finalize() -> None:
    """
    测试说明：
    测试场景标识：
    test_real_chain_blocker_marks_no_business_result_and_blocks_report_finalize
    分类异议阻断时必须返回结构化 reason/job 字段，且报表 strict finalize 不可成功。
    """
    client = TestClient(app)
    with get_engine().begin() as connection:
        connection.execute(
            update(classifications)
            .where(classifications.c.id == "classification:txn_vendor_1")
            .values(classification_status="pending", status="pending")
        )

    run = client.post(
        "/api/posting/run",
        headers=_finance_headers(),
        json={"company_id": "company_demo", "approval_ticket_id": "approval_ticket_1"},
    )
    assert run.status_code == 409
    detail = run.json()["detail"]
    assert detail["business_result_generated"] is False
    assert detail["job_id"].startswith("posting-run:")
    assert detail["reason_codes"] == ["classification_not_finalized"]

    report = client.post(
        "/api/reports/generate",
        headers=_finance_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
            "requested_template": "auto",
            "report_family": "statutory",
            "strict_mode": False,
            "finalize": True,
        },
    )
    assert report.status_code >= 400


def _finance_headers() -> dict[str, str]:
    return {"X-Keeya-Session-Id": "web:desktop:finance-session"}


def _assert_real_ledger_fixture_readme() -> None:
    readme = Path(__file__).resolve().parents[1] / "fixtures" / "real_ledger" / "README.md"
    assert readme.exists()
    text = readme.read_text(encoding="utf-8")
    assert "OFX" in text
    assert "30" in text
    assert "no real customer" in text.lower()
