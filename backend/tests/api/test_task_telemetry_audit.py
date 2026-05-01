from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from keeya_api.app import app
from keeya_api.infra.database import reset_engine_cache
from keeya_api.infra.telemetry import (
    build_backend_task_lifecycle_events,
    build_batch_ocr_telemetry_events,
    build_ocr_telemetry_events,
)
from tests.api.test_api_approvals import _seed_approval_runtime_db
from tests.api.test_wave_b_classification import _auth_headers, _seed_wave_b_db
from tests.api.test_wave_d_posting import _seed_wave_d_runtime_db
from tests.reportTest.test_reporting_api import _auth_headers as _reporting_auth_headers
from tests.reportTest.test_reporting_api import _seed_reporting_runtime_db


def _assert_iso8601_utc_timestamp(value: str) -> None:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None


def _extract_task_lifecycle_events(
    caplog: pytest.LogCaptureFixture,
    *,
    message_template: str,
    tool_name: str | None = None,
) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for record in caplog.records:
        if record.msg != message_template or not record.args:
            continue
        if isinstance(record.args, tuple):
            event = record.args[0]
        else:
            event = record.args
        if not isinstance(event, dict):
            continue
        if event.get("event_type") not in {"task.created", "task.state_changed"}:
            continue
        if tool_name is not None and event.get("tool_name") != tool_name:
            continue
        events.append(event)
    return events


def _extract_backend_telemetry_events(
    caplog: pytest.LogCaptureFixture,
    *,
    message_template: str,
    tool_name: str | None = None,
) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for record in caplog.records:
        if record.msg != message_template or not record.args:
            continue
        if isinstance(record.args, tuple):
            event = record.args[0]
        else:
            event = record.args
        if not isinstance(event, dict):
            continue
        if tool_name is not None and event.get("tool_name") != tool_name:
            continue
        events.append(event)
    return events


def _assert_task_lifecycle_contract(
    events: list[dict[str, object]],
    *,
    expected_module: str,
    expected_role: str,
    expected_channel: str,
    expected_company_ref: str,
    expected_business_ref_type: str,
    expected_business_ref_id: str,
    expected_final_state: str,
) -> None:
    assert [event["event_type"] for event in events] == [
        "task.created",
        "task.state_changed",
        "task.state_changed",
    ]

    event_ids: set[str] = set()
    shared_job_id: str | None = None
    for event in events:
        event_id = event.get("event_id")
        assert isinstance(event_id, str)
        UUID(event_id)
        event_ids.add(event_id)

        occurred_at = event.get("occurred_at")
        assert isinstance(occurred_at, str)
        _assert_iso8601_utc_timestamp(occurred_at)

        assert event["company_ref"] == expected_company_ref
        assert event["role"] == expected_role
        assert event["channel"] == expected_channel
        assert event["module"] == expected_module
        assert event["business_ref_type"] == expected_business_ref_type
        assert event["business_ref_id"] == expected_business_ref_id

        job_id = event.get("job_id")
        assert isinstance(job_id, str)
        if shared_job_id is None:
            shared_job_id = job_id
        assert job_id == shared_job_id

    assert len(event_ids) == len(events)

    queued_transition = events[1]
    assert queued_transition["previous_task_state"] == "queued"
    assert queued_transition["next_task_state"] == "running"

    final_transition = events[2]
    assert final_transition["previous_task_state"] == "running"
    assert final_transition["next_task_state"] == expected_final_state


def _approval_auth_headers(session_id: str) -> dict[str, str]:
    return {"X-Keeya-Session-Id": session_id}


@pytest.fixture
def approval_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = _seed_approval_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield
    reset_engine_cache()


@pytest.fixture
def classification_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = _seed_wave_b_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield
    reset_engine_cache()


@pytest.fixture
def posting_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = _seed_wave_d_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield
    reset_engine_cache()


@pytest.fixture
def reporting_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = _seed_reporting_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield
    reset_engine_cache()


def test_build_backend_task_lifecycle_events_lock_required_contract_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_backend_task_lifecycle_events_lock_required_contract_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    events = build_backend_task_lifecycle_events(
        module="classification",
        company_id="company_demo",
        role="finance",
        channel="desktop",
        tool_name="classify_transactions",
        job_id="job_classification_1",
        business_ref_type="classification_period",
        business_ref_id="company_demo:2026-04-01:2026-04-30",
        occurred_at="2026-04-15T10:00:00Z",
        task_state="succeeded",
        verification_status="pending",
        job_type="classification",
    )

    _assert_task_lifecycle_contract(
        events,
        expected_module="classification",
        expected_role="finance",
        expected_channel="desktop",
        expected_company_ref="company_demo",
        expected_business_ref_type="classification_period",
        expected_business_ref_id="company_demo:2026-04-01:2026-04-30",
        expected_final_state="succeeded",
    )
    assert events[0]["job_type"] == "classification"
    assert events[0]["tool_name"] == "classify_transactions"


def test_release_scope_audit_ocr_builder_emits_task_lifecycle_contract() -> None:
    """
    测试说明：
    测试场景标识：
    test_release_scope_audit_ocr_builder_emits_task_lifecycle_contract
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    telemetry_events = build_ocr_telemetry_events(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        task_state="requires_user_action",
        verification_status="WARN",
        tool_name="parse_invoice_document",
        job_id="job_parse_audit_1",
        business_ref_type="source_file",
        business_ref_id="file_123",
        occurred_at="2026-04-15T10:00:00Z",
        prompt_id="ocr.parse_invoice_document",
        prompt_version="2026-04-14.v2",
        prompt_path="backend/prompts/tasks/ingestion/parse_invoice_document.md",
        module_hint="ocr",
        prompt_status="completed",
        required_action_type="confirm_fields",
        reason_codes=["legal_risk:siret_missing"],
    )
    task_events = [
        event
        for event in telemetry_events
        if event["event_type"] in {"task.created", "task.state_changed"}
    ]
    _assert_task_lifecycle_contract(
        task_events,
        expected_module="ocr",
        expected_role="finance",
        expected_channel="desktop",
        expected_company_ref="company_demo",
        expected_business_ref_type="source_file",
        expected_business_ref_id="file_123",
        expected_final_state="requires_user_action",
    )


def test_batch_ocr_telemetry_builder_emits_desensitized_summary_events() -> None:
    """
    测试说明：
    测试场景标识：
    test_batch_ocr_telemetry_builder_emits_desensitized_summary_events
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    events = build_batch_ocr_telemetry_events(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        job_id="job_batch_1",
        batch_id="job_batch_1",
        source_batch_id="source_batch_1",
        batch_hash="hash_abc",
        file_count=20,
        success_count=17,
        warn_count=2,
        fail_count=1,
        reason_code="batch_completed_with_failures",
        required_action_type="review_failed_files",
        prompt_version="2026-04-18.v1",
        model_version="gpt-5.4",
        occurred_at="2026-04-18T10:00:00Z",
        partial_processed=False,
    )

    assert [event["event_type"] for event in events] == ["batch.summary"]
    event = events[0]
    assert event["job_id"] == "job_batch_1"
    assert event["batch_id"] == "job_batch_1"
    assert event["source_batch_id"] == "source_batch_1"
    assert event["batch_hash"] == "hash_abc"
    assert event["file_count"] == 20
    assert event["success_count"] == 17
    assert event["warn_count"] == 2
    assert event["fail_count"] == 1
    assert event["reason_code"] == "batch_completed_with_failures"
    assert event["required_action_type"] == "review_failed_files"
    assert event["prompt_version"] == "2026-04-18.v1"
    assert event["model_version"] == "gpt-5.4"
    serialized = str(event)
    assert "api_key" not in serialized.lower()
    assert "raw_values" not in serialized
    assert "confirmed_values" not in serialized


def test_batch_ocr_telemetry_builder_marks_partial_processed_event() -> None:
    """
    测试说明：
    测试场景标识：
    test_batch_ocr_telemetry_builder_marks_partial_processed_event
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    events = build_batch_ocr_telemetry_events(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        job_id="job_batch_timeout",
        batch_id="job_batch_timeout",
        source_batch_id="source_batch_timeout",
        batch_hash="hash_timeout",
        file_count=20,
        success_count=10,
        warn_count=1,
        fail_count=0,
        reason_code="batch_runtime_timeout",
        required_action_type=None,
        prompt_version=None,
        model_version=None,
        occurred_at="2026-04-18T10:01:00Z",
        partial_processed=True,
    )

    assert [event["event_type"] for event in events] == ["batch.partial_processed"]
    assert events[0]["reason_code"] == "batch_runtime_timeout"
    assert events[0]["file_count"] == 20
    assert events[0]["success_count"] == 10


def test_release_scope_audit_reconciliation_match_emits_task_lifecycle_telemetry(
    classification_runtime_db: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_release_scope_audit_reconciliation_match_emits_task_lifecycle_telemetry
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    caplog.set_level(logging.INFO)

    response = client.post(
        "/api/reconciliation/match",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
            "batch_mode": False,
        },
    )

    assert response.status_code == 200
    task_events = _extract_task_lifecycle_events(
        caplog,
        message_template="classification_telemetry %s",
        tool_name="match_invoice",
    )
    _assert_task_lifecycle_contract(
        task_events,
        expected_module="classification",
        expected_role="finance",
        expected_channel="desktop",
        expected_company_ref="company_demo",
        expected_business_ref_type="approval_ticket",
        expected_business_ref_id="approval_ticket_1",
        expected_final_state="succeeded",
    )


def test_release_scope_audit_classification_run_emits_task_lifecycle_telemetry(
    classification_runtime_db: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_release_scope_audit_classification_run_emits_task_lifecycle_telemetry
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    reconciliation_response = client.post(
        "/api/reconciliation/match",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
            "batch_mode": False,
        },
    )
    assert reconciliation_response.status_code == 200

    caplog.clear()
    caplog.set_level(logging.INFO)
    response = client.post(
        "/api/classifications/run",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert response.status_code == 200
    task_events = _extract_task_lifecycle_events(
        caplog,
        message_template="classification_telemetry %s",
        tool_name="classify_transactions",
    )
    _assert_task_lifecycle_contract(
        task_events,
        expected_module="classification",
        expected_role="finance",
        expected_channel="desktop",
        expected_company_ref="company_demo",
        expected_business_ref_type="classification_period",
        expected_business_ref_id="company_demo:2026-04-01:2026-04-30",
        expected_final_state="succeeded",
    )


def test_release_scope_audit_approval_submit_emits_task_lifecycle_telemetry(
    approval_runtime_db: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_release_scope_audit_approval_submit_emits_task_lifecycle_telemetry
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    caplog.set_level(logging.INFO)

    response = client.post(
        "/api/approvals/expense/submit",
        headers=_approval_auth_headers("teams:chat:employee-session"),
        json={
            "ticket_id": "approval_expense_api_telemetry_1",
            "source_doc_id": "invoice_demo_api_telemetry_1",
            "amount_minor": 300000,
            "currency": "EUR",
            "source_channel": "team_bot",
            "verification_status": "PASS",
        },
    )

    assert response.status_code == 200
    task_events = _extract_task_lifecycle_events(
        caplog,
        message_template="approval_telemetry %s",
        tool_name="submit_expense",
    )
    _assert_task_lifecycle_contract(
        task_events,
        expected_module="approval",
        expected_role="employee",
        expected_channel="team_bot",
        expected_company_ref="company_demo",
        expected_business_ref_type="approval_ticket",
        expected_business_ref_id="approval_expense_api_telemetry_1",
        expected_final_state="succeeded",
    )
    assert response.json()["ticket"]["status"] == "pending_department_head"


def test_release_scope_audit_posting_run_emits_task_lifecycle_telemetry(
    posting_runtime_db: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_release_scope_audit_posting_run_emits_task_lifecycle_telemetry
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    caplog.set_level(logging.INFO)

    response = client.post(
        "/api/posting/run",
        headers=_approval_auth_headers("web:desktop:finance-session"),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
        },
    )

    assert response.status_code == 200
    task_events = _extract_task_lifecycle_events(
        caplog,
        message_template="posting_telemetry %s",
        tool_name="run_posting",
    )
    _assert_task_lifecycle_contract(
        task_events,
        expected_module="reporting",
        expected_role="finance",
        expected_channel="desktop",
        expected_company_ref="company_demo",
        expected_business_ref_type="approval_ticket",
        expected_business_ref_id="approval_ticket_1",
        expected_final_state="succeeded",
    )
    assert response.json()["posting_status"] == "posted"


def test_release_scope_audit_report_generation_emits_backend_telemetry(
    reporting_runtime_db: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_release_scope_audit_report_generation_emits_backend_telemetry
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    caplog.set_level(logging.INFO)

    response = client.post(
        "/api/reports/generate",
        headers=_reporting_auth_headers(),
        json={
            "report_type": "all",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "requested_template": "auto",
            "report_family": "operating",
            "strict_mode": False,
            # 审计用例验证“正式业务结果已持久化”的事件链路，
            # 因此需要显式走定稿路径；默认预览成功不能产生 persisted 事件。
            "finalize": True,
        },
    )

    assert response.status_code == 200
    events = _extract_backend_telemetry_events(
        caplog,
        message_template="reporting_telemetry %s",
        tool_name="generate_report",
    )
    assert [event["event_type"] for event in events] == [
        "task.created",
        "task.state_changed",
        "verification.completed",
        "business.result_persisted",
        "task.state_changed",
    ]
    assert events[0]["module"] == "reporting"
    assert events[0]["job_type"] == "report_generation"
    assert events[0]["business_ref_type"] == "report_period"
    assert events[0]["business_ref_id"] == "company_demo:2026-01-01:2026-01-31:all:operating:pdf"
    assert events[2]["verification_status"] == "WARN"
    # reporting checker 现在会把同一次 WARN 的多条阻断证据一起写入 telemetry。
    # 这里锁住完整 reason code 列表，避免后续只保留第一条而掩盖发布审计样本中的具体缺口。
    assert events[2]["reason_codes"] == [
        "enterprise_profile_conflict",
        "unmapped_pcg_account",
        "cash_flow_reconciliation_gap",
    ]
    assert events[3]["result_ref_type"] == "report_artifact"
    assert events[3]["result_ref_id"] == response.json()["artifacts"][0]["id"]
    assert events[4]["next_task_state"] == "succeeded"
