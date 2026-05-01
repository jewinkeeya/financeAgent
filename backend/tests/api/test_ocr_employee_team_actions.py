from __future__ import annotations

import json
import os
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update
from sqlalchemy.engine import Connection

from keeya_api.app import create_app
from keeya_api.infra.database import reset_engine_cache
from keeya_api.memory.files import read_working_set_payload
from keeya_skills.result import SkillResult
from migrations.schema import (
    audit_logs,
    companies,
    invoices,
    job_items,
    jobs,
    user_company_access,
    metadata,
    notification_logs,
    notifications,
    sessions,
    source_files,
    users,
    work_items,
)


def _build_parse_skill_result(
    *,
    verification_status: str,
    required_action_type: str,
    checker_message: str,
    reason_codes: list[str] | None = None,
) -> SkillResult:
    return SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="not_implemented",
        payload={
            "message": checker_message,
            "raw_values": {"supplier_name": "ACME"},
            "normalized_values": {
                "supplier_name": "ACME",
                "invoice_date": "2026-04-01",
                "amount_ttc": 120.5,
            },
            "confirmed_values": {},
            "checker": {
                "verification_status": verification_status,
                "required_action_type": required_action_type,
                "checker_message": checker_message,
                "reason_codes": reason_codes or [],
            },
        },
    )


def _bootstrap_employee_action_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'ocr_employee_team_actions.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            companies.insert(),
            [
                {"id": "company_demo", "name": "Demo Company"},
                {"id": "company_other", "name": "Other Company"},
            ],
        )
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
                {"id": "user_employee_2", "email": "employee-2@example.com"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
                {
                    "id": "access_employee_2",
                    "company_id": "company_demo",
                    "user_id": "user_employee_2",
                    "role": "employee",
                },
                {
                    "id": "access_finance_1",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "teams:chat:employee-session-1",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "teams:chat:employee-session-2",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_2",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "web:desktop:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
            ],
        )
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": "file_team_bot_confirm_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_team_bot_confirm_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-team-bot-confirm-1",
                    "source_channel": "team_bot",
                    "uploader_id": "user_employee_1",
                },
                {
                    "id": "file_team_bot_missing_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_team_bot_missing_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 2048,
                    "checksum": "checksum-file-team-bot-missing-1",
                    "source_channel": "team_bot",
                    "uploader_id": "user_employee_1",
                },
                {
                    "id": "file_team_bot_missing_2",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_team_bot_missing_2.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 2048,
                    "checksum": "checksum-file-team-bot-missing-2",
                    "source_channel": "team_bot",
                    "uploader_id": "user_employee_1",
                },
                {
                    "id": "file_team_bot_replacement_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_team_bot_replacement_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 4096,
                    "checksum": "checksum-file-team-bot-replacement-1",
                    "source_channel": "team_bot",
                    "uploader_id": "user_employee_1",
                },
                {
                    "id": "file_other_company_replacement_1",
                    "company_id": "company_other",
                    "storage_key": "uploads/file_other_company_replacement_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 4096,
                    "checksum": "checksum-file-other-company-replacement-1",
                    "source_channel": "team_bot",
                    "uploader_id": "user_employee_1",
                },
            ],
        )
    engine.dispose()
    return database_url


def _ocr_auth_headers(
    *,
    actor_id: str,
    role: str,
    channel: str,
    company_id: str = "company_demo",
) -> dict[str, str]:
    del role, company_id
    session_id = {
        ("user_employee_1", "team_bot"): "teams:chat:employee-session-1",
        ("user_employee_2", "team_bot"): "teams:chat:employee-session-2",
        ("user_finance_1", "desktop"): "web:desktop:finance-session",
    }[(actor_id, channel)]
    return {
        "X-Keeya-Session-Id": session_id,
        "X-Keeya-Request-Source": "page_action",
    }


def _serialize_utc(value: datetime) -> str:
    normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return normalized.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _working_set_path(memory_root: Path, filename: str) -> Path:
    candidates = sorted(memory_root.glob(f"companies/company_demo/sessions/team_bot/*/{filename}"))
    assert len(candidates) == 1
    return candidates[0]


def _parse_invoice_payload(
    *,
    source_file_id: str,
    required_actor_id: str = "user_employee_1",
) -> dict[str, object]:
    return {
        "source_file_id": source_file_id,
        "source_channel": "team_bot",
        "actor_id": required_actor_id,
        "role": "employee",
        "channel": "team_bot",
        "locale": "fr-FR",
        "company_id": "company_demo",
    }


def _submit_team_bot_invoice_and_process(
    *,
    client: TestClient,
    source_file_id: str,
    verification_status: str,
    required_action_type: str,
    checker_message: str,
) -> str:
    payload = _parse_invoice_payload(source_file_id=source_file_id)
    with patch("keeya_api.application.ocr.dispatch_tool_call") as api_dispatch_mock:
        submit_response = client.post(
            "/ocr/parse-invoice",
            json=payload,
            headers=_ocr_auth_headers(
                actor_id=str(payload["actor_id"]),
                role=str(payload["role"]),
                channel=str(payload["channel"]),
            ),
        )
    api_dispatch_mock.assert_not_called()
    assert submit_response.status_code == 202
    submit_payload = submit_response.json()

    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
        return_value=_build_parse_skill_result(
            verification_status=verification_status,
            required_action_type=required_action_type,
            checker_message=checker_message,
            reason_codes=["employee_action_required"],
        ),
    ):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job(submit_payload["job_id"]) is True

    return str(submit_payload["job_id"])


def _load_employee_action_fields(source_file_id: str) -> dict[str, object]:
    engine = create_engine(os.environ["KEEYA_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            job_row = (
                connection.execute(
                    select(jobs)
                    .where(jobs.c.business_ref_id == source_file_id)
                    .order_by(jobs.c.created_at.desc())
                )
                .mappings()
                .one()
            )
            current_item = (
                connection.execute(
                    select(job_items).where(job_items.c.id == job_row["current_job_item_id"])
                )
                .mappings()
                .one()
            )
            notification_row = (
                connection.execute(
                    select(notifications)
                    .where(notifications.c.job_id == job_row["id"])
                    .order_by(notifications.c.message_version.desc())
                )
                .mappings()
                .first()
            )
    finally:
        engine.dispose()

    assert notification_row is not None
    assert current_item["action_token"] is not None
    assert current_item["action_expires_at"] is not None
    message_version = int(notification_row["message_version"])
    return {
        "source_file_id": source_file_id,
        "job_id": str(job_row["id"]),
        "job_item_id": str(current_item["id"]),
        "job_version": int(job_row["job_version"]),
        "message_version": message_version,
        "object_version": (
            f"ocr_action:{job_row['id']}:{current_item['id']}:"
            f"{int(job_row['job_version'])}:{message_version}"
        ),
        "action_type": str(current_item["blocked_action_type"]),
        "action_token": str(current_item["action_token"]),
        "action_expires_at": _serialize_utc(current_item["action_expires_at"]),
    }


def _build_employee_action_payload(
    *,
    source_file_id: str,
    employee_decision: str,
    feedback_note: str | None = None,
    replacement_source_file_id: str | None = None,
    **overrides: object,
) -> dict[str, object]:
    payload: dict[str, object] = {
        **_load_employee_action_fields(source_file_id),
        "actor_id": "user_employee_1",
        "role": "employee",
        "channel": "team_bot",
        "company_id": "company_demo",
        "employee_decision": employee_decision,
        "feedback_note": feedback_note,
        "replacement_source_file_id": replacement_source_file_id,
        "resume_target": (
            "replacement_ocr_job"
            if replacement_source_file_id is not None
            else "finance_confirm_fields"
        ),
        "locale": "fr-FR",
    }
    payload.update(overrides)
    return payload


@pytest.fixture(autouse=True)
def runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[None, None, None]:
    database_url = _bootstrap_employee_action_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield
    reset_engine_cache()


def test_employee_correct_hands_off_to_finance_without_confirming_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_correct_hands_off_to_finance_without_confirming_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    job_id = _submit_team_bot_invoice_and_process(
        client=client,
        source_file_id="file_team_bot_confirm_1",
        verification_status="WARN",
        required_action_type="confirm_fields",
        checker_message="Employee should confirm whether the OCR looks right",
    )

    action_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_confirm_1",
        employee_decision="correct",
    )
    response = client.post(
        "/ocr/employee-team-action",
        json=action_payload,
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["job_id"] == job_id
    assert payload["task_state"] == "requires_user_action"
    assert payload["required_action_type"] == "confirm_fields"
    assert payload["required_actor_role"] == "finance"
    assert payload["action_token"] is None
    assert payload["action_expires_at"] is None
    assert payload["object_version"] is None
    assert payload["employee_resolution_payload"]["decision"] == "correct"
    assert payload["employee_resolution_payload"]["outcome"] == "finance_handoff"
    assert payload["employee_resolution_payload"]["has_replacement"] is False

    engine = create_engine(os.environ["KEEYA_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            job_row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
            assert job_row["required_actor_role"] == "finance"
            assert job_row["required_actor_ref"] is None
            assert job_row["task_state"] == "requires_user_action"

            invoice_row = connection.execute(select(invoices)).mappings().one()
            assert invoice_row["confirmation_status"] == "pending_review"

            work_item_row = connection.execute(select(work_items)).mappings().one()
            assert work_item_row["required_action_type"] == "confirm_fields"
            assert work_item_row["assignee_role"] == "finance"
            assert work_item_row["assignee_user_id"] is None
            assert work_item_row["closed_at"] is None

            notification_rows = (
                connection.execute(select(notifications).order_by(notifications.c.message_version))
                .mappings()
                .all()
            )
            assert [row["event_type"] for row in notification_rows] == [
                "accepted",
                "requires_user_action",
                "requires_user_action",
                "requires_user_action",
            ]
            assert notification_rows[-1]["channel"] == "desktop"
            assert notification_rows[-1]["next_action"] == "confirm_fields"

            resolution_audit = (
                connection.execute(
                    select(audit_logs).where(audit_logs.c.action == "ocr.employee_action_resolved")
                )
                .mappings()
                .one()
            )
            reason = json.loads(str(resolution_audit["reason"]))
            assert reason["decision"] == "correct"
            assert reason["outcome"] == "finance_handoff"
            assert "confirmed_fields" not in reason

            ocr_invoice_row = (
                connection.exec_driver_sql(
                    """
                SELECT confirmed_fields_json
                FROM ocr_invoice_records
                WHERE company_id = :company_id AND source_file_id = :source_file_id
                """,
                    {
                        "company_id": "company_demo",
                        "source_file_id": "file_team_bot_confirm_1",
                    },
                )
                .mappings()
                .one()
            )
            assert ocr_invoice_row["confirmed_fields_json"] in (None, "null")
    finally:
        engine.dispose()


def test_employee_team_action_persists_short_term_memory_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_team_action_persists_short_term_memory_snapshot
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    memory_root = tmp_path / "runtime-memory"
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(memory_root))
    client = TestClient(create_app())
    _submit_team_bot_invoice_and_process(
        client=client,
        source_file_id="file_team_bot_confirm_1",
        verification_status="WARN",
        required_action_type="confirm_fields",
        checker_message="Employee should confirm whether the OCR looks right",
    )

    action_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_confirm_1",
        employee_decision="correct",
        feedback_note="Looks good from the employee side.",
    )
    response = client.post(
        "/ocr/employee-team-action",
        json=action_payload,
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert response.status_code == 202
    request_context = read_working_set_payload(_working_set_path(memory_root, "request-context.md"))
    session_memory = read_working_set_payload(_working_set_path(memory_root, "session-memory.md"))
    recent_turns = read_working_set_payload(_working_set_path(memory_root, "recent-turns.md"))

    assert request_context["submit_result"] == "accepted"
    assert request_context["card_action_type"] == "confirm_fields"
    assert request_context["task_status"] == "requires_user_action"
    assert request_context["verification_status"] == "WARN"
    assert request_context["job_id"]
    assert request_context["message_version"] == action_payload["message_version"]
    assert request_context["text_value_summary"] == "Looks good from the employee side."
    assert session_memory["latest_approval_action"] == "confirm_fields"
    assert session_memory["latest_actor"] == "user_employee_1"
    assert session_memory["latest_ticket_state"] == "requires_user_action"
    assert session_memory["next_required_action"] == "confirm_fields"
    assert recent_turns[-1]["actor"] == "team_bot"


def test_employee_team_action_conflict_only_writes_rejection_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_team_action_conflict_only_writes_rejection_snapshot
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    memory_root = tmp_path / "runtime-memory"
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(memory_root))
    client = TestClient(create_app())
    _submit_team_bot_invoice_and_process(
        client=client,
        source_file_id="file_team_bot_confirm_1",
        verification_status="WARN",
        required_action_type="confirm_fields",
        checker_message="Employee should review ambiguous OCR fields",
    )

    valid_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_confirm_1",
        employee_decision="correct",
    )
    response = client.post(
        "/ocr/employee-team-action",
        json={**valid_payload, "message_version": 99},
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert response.status_code == 410
    request_context = read_working_set_payload(_working_set_path(memory_root, "request-context.md"))
    session_memory = read_working_set_payload(_working_set_path(memory_root, "session-memory.md"))

    assert request_context["submit_result"] == "stale_rejected"
    assert request_context["card_action_type"] == "confirm_fields"
    assert request_context["job_id"] == valid_payload["job_id"]
    assert request_context["message_version"] == 99
    assert request_context["stale_reason"] == "message_version_mismatch"
    assert session_memory["last_submit_result"] == "stale_rejected"
    assert session_memory.get("latest_approval_action") != "confirm_fields"


def test_employee_incorrect_handoff_replay_returns_410_without_duplicate_side_effects() -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_incorrect_handoff_replay_returns_410_without_duplicate_side_effects
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    _submit_team_bot_invoice_and_process(
        client=client,
        source_file_id="file_team_bot_confirm_1",
        verification_status="WARN",
        required_action_type="confirm_fields",
        checker_message="Employee should review ambiguous OCR fields",
    )

    action_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_confirm_1",
        employee_decision="incorrect",
        feedback_note="The amount looks wrong.",
    )
    first_response = client.post(
        "/ocr/employee-team-action",
        json=action_payload,
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )
    replay_response = client.post(
        "/ocr/employee-team-action",
        json=action_payload,
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )
    mismatched_replay_response = client.post(
        "/ocr/employee-team-action",
        json={**action_payload, "feedback_note": "A different note."},
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert first_response.status_code == 202
    assert replay_response.status_code == 410
    assert first_response.json()["action_token"] is None
    assert first_response.json()["object_version"] is None
    assert replay_response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert mismatched_replay_response.status_code == 410
    mismatch_detail = mismatched_replay_response.json()["detail"]
    assert mismatch_detail["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert mismatch_detail["internal_reason_code"] == "payload_mismatch"
    assert mismatch_detail["job_version"] == action_payload["job_version"]

    engine = create_engine(os.environ["KEEYA_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            assert (
                len(
                    connection.execute(
                        select(audit_logs).where(
                            audit_logs.c.action == "ocr.employee_action_resolved"
                        )
                    )
                    .mappings()
                    .all()
                )
                == 1
            )
            assert len(connection.execute(select(notification_logs)).mappings().all()) == 4
    finally:
        engine.dispose()


def test_employee_incorrect_missing_file_without_replacement_hands_off_to_finance() -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_incorrect_missing_file_without_replacement_hands_off_to_finance
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    _submit_team_bot_invoice_and_process(
        client=client,
        source_file_id="file_team_bot_missing_1",
        verification_status="FAIL",
        required_action_type="upload_missing_file",
        checker_message="Employee must provide a clearer file",
    )

    action_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_missing_1",
        employee_decision="incorrect",
        feedback_note="I cannot provide another file.",
    )
    response = client.post(
        "/ocr/employee-team-action",
        json=action_payload,
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["task_state"] == "requires_user_action"
    assert payload["required_action_type"] == "confirm_fields"
    assert payload["required_actor_role"] == "finance"
    assert payload["action_token"] is None
    assert payload["action_expires_at"] is None
    assert payload["object_version"] is None
    assert payload["employee_resolution_payload"]["decision"] == "incorrect"
    assert payload["employee_resolution_payload"]["outcome"] == "finance_handoff"

    engine = create_engine(os.environ["KEEYA_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            invoice_row = connection.execute(select(invoices)).mappings().one()
            assert invoice_row["confirmation_status"] == "pending_review"

            work_item_row = connection.execute(select(work_items)).mappings().one()
            assert work_item_row["required_action_type"] == "confirm_fields"
            assert work_item_row["assignee_role"] == "finance"
            assert "cannot provide" in str(work_item_row["summary"])
    finally:
        engine.dispose()


def test_employee_action_rejects_stale_object_version_cross_actor_and_expired_action() -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_action_rejects_stale_object_version_cross_actor_and_expired_action
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    _submit_team_bot_invoice_and_process(
        client=client,
        source_file_id="file_team_bot_confirm_1",
        verification_status="WARN",
        required_action_type="confirm_fields",
        checker_message="Employee should review ambiguous OCR fields",
    )

    valid_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_confirm_1",
        employee_decision="correct",
    )
    stale_response = client.post(
        "/ocr/employee-team-action",
        json={**valid_payload, "object_version": "ocr_action:stale"},
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )
    cross_actor_response = client.post(
        "/ocr/employee-team-action",
        json={**valid_payload, "actor_id": "user_employee_2"},
        headers=_ocr_auth_headers(
            actor_id="user_employee_2",
            role="employee",
            channel="team_bot",
        ),
    )

    engine = create_engine(os.environ["KEEYA_DATABASE_URL"])
    expired_at = datetime.now(UTC) - timedelta(hours=1)
    try:
        with engine.begin() as connection:
            job_row = connection.execute(select(jobs)).mappings().one()
            connection.execute(
                update(jobs)
                .where(jobs.c.id == job_row["id"])
                .values(deadline_at=expired_at, updated_at=expired_at)
            )
            connection.execute(
                update(job_items)
                .where(job_items.c.id == job_row["current_job_item_id"])
                .values(action_expires_at=expired_at, updated_at=expired_at)
            )
    finally:
        engine.dispose()

    expired_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_confirm_1",
        employee_decision="correct",
    )
    expired_response = client.post(
        "/ocr/employee-team-action",
        json=expired_payload,
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert stale_response.status_code == 410
    assert stale_response.json()["detail"]["internal_reason_code"] == "object_version_mismatch"
    assert cross_actor_response.status_code == 410
    assert cross_actor_response.json()["detail"]["internal_reason_code"] == "actor_mismatch"
    assert expired_response.status_code == 410
    assert expired_response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"


@pytest.mark.parametrize(
    ("payload_override", "expected_reason_code"),
    [
        ({"job_item_id": "stale_job_item_id"}, "job_item_mismatch"),
        ({"job_version": 99}, "job_version_mismatch"),
        ({"message_version": 99}, "message_version_mismatch"),
        ({"action_type": "upload_missing_file"}, "action_type_mismatch"),
        ({"resume_target": "replacement_ocr_job"}, "resume_target_mismatch"),
    ],
)
def test_employee_action_rejects_explicit_round_mismatches(
    payload_override: dict[str, object],
    expected_reason_code: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_action_rejects_explicit_round_mismatches
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    _submit_team_bot_invoice_and_process(
        client=client,
        source_file_id="file_team_bot_confirm_1",
        verification_status="WARN",
        required_action_type="confirm_fields",
        checker_message="Employee should review ambiguous OCR fields",
    )

    valid_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_confirm_1",
        employee_decision="correct",
    )
    response = client.post(
        "/ocr/employee-team-action",
        json={**valid_payload, **payload_override},
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert response.status_code == 410
    assert response.json()["detail"]["internal_reason_code"] == expected_reason_code


def test_employee_handoff_cas_rejects_newer_message_before_overwrite() -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_handoff_cas_rejects_newer_message_before_overwrite
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    job_id = _submit_team_bot_invoice_and_process(
        client=client,
        source_file_id="file_team_bot_confirm_1",
        verification_status="WARN",
        required_action_type="confirm_fields",
        checker_message="Employee should review ambiguous OCR fields",
    )
    action_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_confirm_1",
        employee_decision="correct",
    )

    from keeya_api.infra.ocr_task import employee_actions

    original_validate = employee_actions._validate_employee_team_action_round

    def insert_newer_message_after_validation(*args: Any, **kwargs: Any) -> None:
        original_validate(*args, **kwargs)
        connection = args[0]
        assert isinstance(connection, Connection)
        now = datetime.now(UTC)
        message_version = int(str(action_payload["message_version"])) + 1
        # 模拟员工卡片校验刚通过后，另一条更新消息已经发布。
        # 后续 CAS 必须把 message_version 纳入原子谓词，否则 late action 会把
        # 新消息轮次覆盖成 finance handoff。
        connection.execute(
            notifications.insert().values(
                id=str(uuid4()),
                company_id="company_demo",
                job_id=job_id,
                recipient_id="user_employee_1",
                channel="team_bot",
                event_type="requires_user_action",
                job_type="invoice_ocr",
                task_state="requires_user_action",
                object_type="source_file",
                object_id="file_team_bot_confirm_1",
                summary="newer employee message",
                required_actor_role="employee",
                next_action="confirm_fields",
                deeplink_url=f"/ocr/{job_id}",
                deadline_at=None,
                message_version=message_version,
                dedupe_key=f"{job_id}:race:{message_version}",
                created_at=now,
            )
        )

    with patch.object(
        employee_actions,
        "_validate_employee_team_action_round",
        side_effect=insert_newer_message_after_validation,
    ):
        response = client.post(
            "/ocr/employee-team-action",
            json=action_payload,
            headers=_ocr_auth_headers(
                actor_id="user_employee_1",
                role="employee",
                channel="team_bot",
            ),
        )

    assert response.status_code == 410
    assert response.json()["detail"]["internal_reason_code"] == "message_version_mismatch"
    engine = create_engine(os.environ["KEEYA_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            job_row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
            assert job_row["required_actor_role"] == "employee"

            assert (
                len(
                    connection.execute(
                        select(notifications).where(
                            notifications.c.job_id == job_id,
                            notifications.c.channel == "desktop",
                        )
                    )
                    .mappings()
                    .all()
                )
                == 0
            )
            assert (
                len(
                    connection.execute(
                        select(audit_logs).where(
                            audit_logs.c.action == "ocr.employee_action_resolved"
                        )
                    )
                    .mappings()
                    .all()
                )
                == 0
            )
    finally:
        engine.dispose()


def test_employee_incorrect_with_replacement_supersedes_old_job_and_creates_new_job() -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_incorrect_with_replacement_supersedes_old_job_and_creates_new_job
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    old_job_id = _submit_team_bot_invoice_and_process(
        client=client,
        source_file_id="file_team_bot_missing_1",
        verification_status="FAIL",
        required_action_type="upload_missing_file",
        checker_message="Employee must provide a clearer file",
    )

    action_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_missing_1",
        employee_decision="incorrect",
        feedback_note="Uploaded a clearer replacement.",
        replacement_source_file_id="file_team_bot_replacement_1",
    )
    response = client.post(
        "/ocr/employee-team-action",
        json=action_payload,
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )
    assert response.status_code == 202
    payload = response.json()
    assert payload["job_id"] == old_job_id
    assert payload["task_state"] == "expired"
    assert payload["is_superseded"] is True
    assert payload["stale_reason"] == "superseded"
    assert payload["employee_resolution_payload"]["outcome"] == "replacement_submitted"
    new_job_id = payload["employee_resolution_payload"]["new_job_id"]
    assert isinstance(new_job_id, str)
    assert payload["superseded_by_job_id"] == new_job_id

    replay_response = client.post(
        "/ocr/employee-team-action",
        json=action_payload,
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )
    mismatched_replay_response = client.post(
        "/ocr/employee-team-action",
        json={**action_payload, "feedback_note": "Changed after replacement."},
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )
    assert replay_response.status_code == 410
    assert replay_response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert mismatched_replay_response.status_code == 410

    engine = create_engine(os.environ["KEEYA_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            old_job_row = (
                connection.execute(select(jobs).where(jobs.c.id == old_job_id)).mappings().one()
            )
            new_job_row = (
                connection.execute(select(jobs).where(jobs.c.id == new_job_id)).mappings().one()
            )
            assert old_job_row["task_state"] == "expired"
            assert old_job_row["expired_reason"] == "superseded_by_newer_version"
            assert old_job_row["superseded_by_job_id"] == new_job_id
            assert new_job_row["task_state"] == "queued"
            assert new_job_row["business_ref_id"] == "file_team_bot_replacement_1"
            assert new_job_row["initiator_id"] == "user_employee_1"

            old_work_item = (
                connection.execute(select(work_items).where(work_items.c.job_id == old_job_id))
                .mappings()
                .one()
            )
            assert old_work_item["closed_at"] is not None

            notification_rows = (
                connection.execute(
                    select(notifications)
                    .where(notifications.c.job_id == old_job_id)
                    .order_by(notifications.c.message_version)
                )
                .mappings()
                .all()
            )
            assert [row["event_type"] for row in notification_rows] == [
                "accepted",
                "requires_user_action",
                "requires_user_action",
                "expired",
            ]
    finally:
        engine.dispose()


def test_employee_replacement_rejects_cross_company_file_without_superseding() -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_replacement_rejects_cross_company_file_without_superseding
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    old_job_id = _submit_team_bot_invoice_and_process(
        client=client,
        source_file_id="file_team_bot_missing_1",
        verification_status="FAIL",
        required_action_type="upload_missing_file",
        checker_message="Employee must provide a clearer file",
    )

    action_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_missing_1",
        employee_decision="incorrect",
        replacement_source_file_id="file_other_company_replacement_1",
    )
    response = client.post(
        "/ocr/employee-team-action",
        json=action_payload,
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert response.status_code == 404
    engine = create_engine(os.environ["KEEYA_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            old_job_row = (
                connection.execute(select(jobs).where(jobs.c.id == old_job_id)).mappings().one()
            )
            assert old_job_row["task_state"] == "requires_user_action"
            assert old_job_row["superseded_by_job_id"] is None
    finally:
        engine.dispose()


def test_employee_replacement_rejects_reusing_job_linked_to_another_old_task() -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_replacement_rejects_reusing_job_linked_to_another_old_task
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    first_old_job_id = _submit_team_bot_invoice_and_process(
        client=client,
        source_file_id="file_team_bot_missing_1",
        verification_status="FAIL",
        required_action_type="upload_missing_file",
        checker_message="Employee must provide a clearer file",
    )
    second_old_job_id = _submit_team_bot_invoice_and_process(
        client=client,
        source_file_id="file_team_bot_missing_2",
        verification_status="FAIL",
        required_action_type="upload_missing_file",
        checker_message="Employee must provide a clearer file",
    )

    first_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_missing_1",
        employee_decision="incorrect",
        replacement_source_file_id="file_team_bot_replacement_1",
    )
    first_response = client.post(
        "/ocr/employee-team-action",
        json=first_payload,
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )
    assert first_response.status_code == 202

    second_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_missing_2",
        employee_decision="incorrect",
        replacement_source_file_id="file_team_bot_replacement_1",
    )
    second_response = client.post(
        "/ocr/employee-team-action",
        json=second_payload,
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert second_response.status_code == 409
    assert second_response.json()["detail"]["reason_code"] == "replacement_job_conflict"
    engine = create_engine(os.environ["KEEYA_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            first_old_job = (
                connection.execute(select(jobs).where(jobs.c.id == first_old_job_id))
                .mappings()
                .one()
            )
            second_old_job = (
                connection.execute(select(jobs).where(jobs.c.id == second_old_job_id))
                .mappings()
                .one()
            )
            assert first_old_job["superseded_by_job_id"] is not None
            assert second_old_job["task_state"] == "requires_user_action"
            assert second_old_job["superseded_by_job_id"] is None
    finally:
        engine.dispose()


def test_employee_team_action_requires_employee_team_bot_auth_and_company_id() -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_team_action_requires_employee_team_bot_auth_and_company_id
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    _submit_team_bot_invoice_and_process(
        client=client,
        source_file_id="file_team_bot_confirm_1",
        verification_status="WARN",
        required_action_type="confirm_fields",
        checker_message="Employee should review ambiguous OCR fields",
    )
    action_payload = _build_employee_action_payload(
        source_file_id="file_team_bot_confirm_1",
        employee_decision="correct",
    )

    missing_company_response = client.post(
        "/ocr/employee-team-action",
        json={key: value for key, value in action_payload.items() if key != "company_id"},
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )
    finance_response = client.post(
        "/ocr/employee-team-action",
        json={
            **action_payload,
            "actor_id": "user_finance_1",
            "role": "finance",
            "channel": "desktop",
        },
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert missing_company_response.status_code == 422
    assert finance_response.status_code == 403
