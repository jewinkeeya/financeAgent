from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from keeya_api.infra.classification_task_store import (
    CLASSIFICATION_JOB_TYPE,
    build_source_classification_active_dedupe_key,
    create_source_intake_task_submission,
    mark_classification_task_succeeded,
)
from keeya_api.infra.database import reset_engine_cache
from keeya_api.routers.classification import router as classification_router
from keeya_domain import SourceChannel, VerificationStatus
from migrations.schema import audit_logs, jobs, notifications
from tests.api.test_wave_b_classification import _seed_wave_b_db

app = FastAPI()
app.include_router(classification_router)


@pytest.fixture(autouse=True)
def classification_task_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = _seed_wave_b_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))
    reset_engine_cache()
    yield
    reset_engine_cache()


def _auth_headers() -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": "web:desktop:finance-session",
        "X-Keeya-Request-Source": "page_action",
    }


def _job_rows() -> list[dict[str, object]]:
    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        rows = connection.execute(select(jobs).order_by(jobs.c.created_at)).mappings().all()
    engine.dispose()
    return [dict(row) for row in rows]


def _notification_rows() -> list[dict[str, object]]:
    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        rows = (
            connection.execute(select(notifications).order_by(notifications.c.message_version))
            .mappings()
            .all()
        )
    engine.dispose()
    return [dict(row) for row in rows]


def test_post_classification_task_accepts_and_reuses_active_job() -> None:
    """
    测试说明：
    测试场景标识：
    test_post_classification_task_accepts_and_reuses_active_job
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    payload = {
        "company_id": "company_demo",
        "period_from": "2026-04-01",
        "period_to": "2026-04-30",
    }
    first = client.post("/api/classifications/run/tasks", json=payload, headers=_auth_headers())
    second = client.post("/api/classifications/run/tasks", json=payload, headers=_auth_headers())

    assert first.status_code == 200
    assert second.status_code == 200
    first_payload = first.json()
    second_payload = second.json()
    assert first_payload["accepted"] is True
    assert first_payload["status"] == "accepted"
    assert first_payload["job_type"] == "classification"
    assert first_payload["task_state"] == "queued"
    assert first_payload["verification_status"] == "pending"
    assert first_payload["message_version"] == 1
    assert second_payload["job_id"] == first_payload["job_id"]
    assert second_payload["message_version"] == 1

    job_rows = _job_rows()
    notification_rows = _notification_rows()
    assert len(job_rows) == 1
    assert job_rows[0]["dedupe_key"] == "classification:v1:p:2026-04-01:2026-04-30:active"
    assert job_rows[0]["business_ref_type"] == "classification_period"
    assert str(job_rows[0]["business_ref_id"]).startswith("cls:")
    assert [row["event_type"] for row in notification_rows] == ["accepted"]


def test_source_intake_reuses_terminal_job_without_blocking_public_period_rerun() -> None:
    """
    测试说明：
    测试场景标识：
    test_source_intake_reuses_terminal_job_without_blocking_public_period_rerun
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        source_submission = create_source_intake_task_submission(
            connection,
            company_id="company_demo",
            initiator_id="user_finance_1",
            source_channel=SourceChannel.DESKTOP,
            job_type=CLASSIFICATION_JOB_TYPE,
            business_ref_type="classification_source_file",
            business_ref_id="source_statement_1",
            active_dedupe_key=build_source_classification_active_dedupe_key(
                source_file_id="source_statement_1",
                period_from="2026-04-01",
                period_to="2026-04-30",
            ),
            accepted_message="classification source intake accepted",
        )
    mark_classification_task_succeeded(
        source_submission.job_id,
        verification_status=VerificationStatus.PASS,
        summary_message="source classification completed",
        reason_code=None,
    )
    with engine.begin() as connection:
        reused_source_submission = create_source_intake_task_submission(
            connection,
            company_id="company_demo",
            initiator_id="user_finance_1",
            source_channel=SourceChannel.DESKTOP,
            job_type=CLASSIFICATION_JOB_TYPE,
            business_ref_type="classification_source_file",
            business_ref_id="source_statement_1",
            active_dedupe_key=build_source_classification_active_dedupe_key(
                source_file_id="source_statement_1",
                period_from="2026-04-01",
                period_to="2026-04-30",
            ),
            accepted_message="classification source intake accepted",
        )
    engine.dispose()

    first_public = client.post(
        "/api/classifications/run/tasks",
        json={
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
        headers=_auth_headers(),
    )
    assert first_public.status_code == 200
    mark_classification_task_succeeded(
        first_public.json()["job_id"],
        verification_status=VerificationStatus.PASS,
        summary_message="public classification completed",
        reason_code=None,
    )
    second_public = client.post(
        "/api/classifications/run/tasks",
        json={
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
        headers=_auth_headers(),
    )

    assert reused_source_submission.job_id == source_submission.job_id
    assert reused_source_submission.is_new is False
    assert second_public.status_code == 200
    assert second_public.json()["job_id"] != first_public.json()["job_id"]
    source_jobs = [
        row
        for row in _job_rows()
        if row["business_ref_type"] == "classification_source_file"
    ]
    public_jobs = [
        row
        for row in _job_rows()
        if row["business_ref_type"] == "classification_period"
    ]
    assert len(source_jobs) == 1
    assert source_jobs[0]["dedupe_key"] == build_source_classification_active_dedupe_key(
        source_file_id="source_statement_1",
        period_from="2026-04-01",
        period_to="2026-04-30",
    )
    assert len(public_jobs) == 2


def test_post_reconciliation_task_accepts_legal_scopes_and_rejects_illegal_scopes() -> None:
    """
    测试说明：
    测试场景标识：
    test_post_reconciliation_task_accepts_legal_scopes_and_rejects_illegal_scopes
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    legal_payloads = [
        {
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
            "batch_mode": False,
        },
        {
            "company_id": "company_demo",
            "transaction_id": "txn_bank_fee_1",
            "batch_mode": False,
        },
        {"company_id": "company_demo", "batch_mode": True},
    ]
    responses = [
        client.post("/api/reconciliation/match/tasks", json=payload, headers=_auth_headers())
        for payload in legal_payloads
    ]

    assert [response.status_code for response in responses] == [200, 200, 200]
    assert {response.json()["job_type"] for response in responses} == {"reconciliation"}
    assert {response.json()["verification_status"] for response in responses} == {"pending"}

    invalid_approval_and_transaction = client.post(
        "/api/reconciliation/match/tasks",
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
            "transaction_id": "txn_bank_fee_1",
            "batch_mode": False,
        },
        headers=_auth_headers(),
    )
    invalid_batch_with_id = client.post(
        "/api/reconciliation/match/tasks",
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
            "batch_mode": True,
        },
        headers=_auth_headers(),
    )

    assert invalid_approval_and_transaction.status_code == 422
    assert invalid_batch_with_id.status_code == 422
    assert len(_job_rows()) == 3
    assert {
        row["dedupe_key"]
        for row in _job_rows()
    } == {
        "reconciliation:v1:a:17:approval_ticket_1:active",
        "reconciliation:v1:t:14:txn_bank_fee_1:active",
        "reconciliation:v1:b:active",
    }


def test_async_acceptance_rejects_cross_company_and_overlong_scope_before_job_creation() -> None:
    """
    测试说明：
    测试场景标识：
    test_async_acceptance_rejects_cross_company_and_overlong_scope_before_job_creation
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    cross_company = client.post(
        "/api/classifications/run/tasks",
        json={
            "company_id": "company_other",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
        headers=_auth_headers(),
    )
    overlong_scope = client.post(
        "/api/classifications/run/tasks",
        json={
            "company_id": "company_demo",
            "period_from": "2026-" + ("0" * 240),
            "period_to": "2026-04-30",
        },
        headers=_auth_headers(),
    )
    invalid_period = client.post(
        "/api/classifications/run/tasks",
        json={
            "company_id": "company_demo",
            "period_from": "2026-04-01T00:00:00",
            "period_to": "2026-04-30",
        },
        headers=_auth_headers(),
    )
    reversed_period = client.post(
        "/api/classifications/run/tasks",
        json={
            "company_id": "company_demo",
            "period_from": "2026-05-01",
            "period_to": "2026-04-30",
        },
        headers=_auth_headers(),
    )

    assert cross_company.status_code == 403
    assert overlong_scope.status_code == 422
    assert invalid_period.status_code == 422
    assert reversed_period.status_code == 422
    assert _job_rows() == []


def test_terminal_dedupe_release_allows_same_classification_scope_to_rerun() -> None:
    """
    测试说明：
    测试场景标识：
    test_terminal_dedupe_release_allows_same_classification_scope_to_rerun
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_api.infra.classification_task_store import mark_classification_task_succeeded

    client = TestClient(app)
    payload = {
        "company_id": "company_demo",
        "period_from": "2026-04-01",
        "period_to": "2026-04-30",
    }
    first = client.post("/api/classifications/run/tasks", json=payload, headers=_auth_headers())
    assert first.status_code == 200

    mark_classification_task_succeeded(
        first.json()["job_id"],
        verification_status="PASS",
        summary_message="classification task completed",
        reason_code=None,
    )
    second = client.post("/api/classifications/run/tasks", json=payload, headers=_auth_headers())

    assert second.status_code == 200
    assert second.json()["job_id"] != first.json()["job_id"]
    job_rows = _job_rows()
    assert len(job_rows) == 2
    assert str(job_rows[0]["dedupe_key"]).endswith(f":succeeded:{first.json()['job_id']}")
    assert job_rows[1]["dedupe_key"] == "classification:v1:p:2026-04-01:2026-04-30:active"


def test_async_acceptance_writes_created_audit_only_for_new_active_job() -> None:
    """
    测试说明：
    测试场景标识：
    test_async_acceptance_writes_created_audit_only_for_new_active_job
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    payload = {
        "company_id": "company_demo",
        "period_from": "2026-04-01",
        "period_to": "2026-04-30",
    }

    client.post("/api/classifications/run/tasks", json=payload, headers=_auth_headers())
    client.post("/api/classifications/run/tasks", json=payload, headers=_auth_headers())

    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        audit_rows = connection.execute(select(audit_logs)).mappings().all()
    engine.dispose()
    assert [row["action"] for row in audit_rows] == ["job.created"]
