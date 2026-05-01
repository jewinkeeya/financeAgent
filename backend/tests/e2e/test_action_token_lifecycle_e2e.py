from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select

from keeya_api.infra.database import reset_engine_cache
from keeya_teams_bot.action_callback import (
    TeamsActionBinding,
    TeamsActionCallbackRequest,
    handle_teams_action_callback,
)
from migrations.schema import (
    approval_action_logs,
    approval_tickets,
    audit_logs,
    companies,
    job_items,
    jobs,
    metadata,
    notifications,
    users,
)


def _binding(**overrides: object) -> TeamsActionBinding:
    values: dict[str, object] = {
        "company_id": "company_demo",
        "user_id": "user_owner_1",
        "teams_user_id": "teams-user-1",
        "conversation_id": "conversation-1",
        "role": "owner",
        "allowed_actions": frozenset({"approval.approve", "approval.reject"}),
        "data_scope": "company_all",
        "binding_status": "active",
        "teams_tenant_id": "tenant-1",
        "teams_object_id": "aad-owner-1",
    }
    values.update(overrides)
    return TeamsActionBinding(**values)


def _payload(**overrides: object) -> dict[str, object]:
    expires_at = datetime.now(UTC) + timedelta(hours=1)
    payload: dict[str, object] = {
        "schema": "task_action_payload_v1",
        "job_id": "job_approval_1",
        "job_item_id": "job_item_approval_1",
        "job_version": 2,
        "message_version": 3,
        "object_version": "approval_ticket_v2",
        "action_type": "approval.approve",
        "action_token": "raw-token-should-not-leak",
        "actor_id": "teams-user-1",
        "actor_role": "owner",
        "expires_at": expires_at.isoformat().replace("+00:00", "Z"),
        "resume_target": "owner_approval",
        "resolution_payload": {
            "ticket_id": "approval_ticket_1",
            "comment": "Approved from Teams card.",
        },
    }
    payload.update(overrides)
    return payload


def _seed_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    action_token: str | None = "raw-token-should-not-leak",
    action_expires_at: datetime | None = None,
    job_state: str = "requires_user_action",
    item_state: str = "requires_user_action",
    required_actor_ref: str = "user_owner_1",
    job_version: int = 2,
    job_type: str = "approval",
    message_version: int | None = None,
    superseded_by_job_id: str | None = None,
) -> str:
    database_url = f"sqlite:///{tmp_path / 'action_token_lifecycle.db'}"
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    engine = create_engine(database_url)
    metadata.create_all(engine)
    expires_at = action_expires_at or datetime.now(UTC) + timedelta(hours=1)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_owner_1", email="owner@example.com"))
        connection.execute(
            users.insert().values(id="user_employee_1", email="employee@example.com")
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_ticket_1",
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_doc_1",
                status="pending_owner",
                current_node="owner_review",
                applicant_id="user_employee_1",
                amount_minor=12000,
                currency="EUR",
                source_channel="team_bot",
            )
        )
        connection.execute(
            jobs.insert().values(
                id="job_approval_1",
                company_id="company_demo",
                job_type=job_type,
                source_channel="team_bot",
                initiator_id="user_employee_1",
                required_actor_role="owner",
                required_actor_ref=required_actor_ref,
                business_ref_type="approval_ticket",
                business_ref_id="approval_ticket_1",
                task_state=job_state,
                verification_status="PASS",
                job_version=job_version,
                current_job_item_id="job_item_approval_1",
                superseded_by_job_id=superseded_by_job_id,
            )
        )
        connection.execute(
            job_items.insert().values(
                id="job_item_approval_1",
                job_id="job_approval_1",
                item_key="approval",
                seq_no=1,
                task_state=item_state,
                job_version=job_version,
                blocked_action_type="approval.approve",
                action_token=action_token,
                action_expires_at=expires_at,
                resume_target="owner_approval",
            )
        )
        if message_version is not None:
            connection.execute(
                notifications.insert().values(
                    id="notification_approval_1",
                    company_id="company_demo",
                    job_id="job_approval_1",
                    recipient_id="user_owner_1",
                    channel="team_bot",
                    event_type="approval.requires_action",
                    job_type=job_type,
                    task_state="requires_user_action",
                    object_type="approval_ticket",
                    object_id="approval_ticket_1",
                    summary="Approval requires owner action.",
                    required_actor_role="owner",
                    next_action="approval.approve",
                    message_version=message_version,
                    dedupe_key=f"job_approval_1:approval:{message_version}",
                )
            )
    engine.dispose()
    return database_url


def _client(binding: TeamsActionBinding | None) -> TestClient:
    app = FastAPI()

    @app.post("/teams/action-callback")
    def _callback(body: Mapping[str, object]) -> JSONResponse:
        result = handle_teams_action_callback(
            TeamsActionCallbackRequest(
                teams_user_id=str(body.get("teams_user_id") or "teams-user-1"),
                conversation_id=str(body.get("conversation_id") or "conversation-1"),
                teams_tenant_id=str(body.get("teams_tenant_id") or "tenant-1"),
                teams_object_id=str(body.get("teams_object_id") or "aad-owner-1"),
                payload=body["payload"],  # type: ignore[arg-type]
            ),
            binding_resolver=lambda _teams_user_id, _conversation_id: binding,
        )
        return JSONResponse(
            status_code=result.http_status,
            content={
                "status": result.status,
                "reason_code": result.reason_code,
                "card": result.card,
            },
        )

    return TestClient(app)


def _allow_verifier_and_capture_mail(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    mail_calls: list[object] = []
    monkeypatch.setattr(
        "keeya_api.application.approval.evaluate_sync_verifier_gate",
        lambda **_kwargs: SimpleNamespace(allow_write=True),
    )
    monkeypatch.setattr(
        "keeya_api.application.approval.send_approval_email_notifications",
        lambda **kwargs: mail_calls.append(kwargs),
    )
    return mail_calls


def _approval_snapshot(database_url: str) -> dict[str, object]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        ticket = (
            connection.execute(
                select(approval_tickets).where(approval_tickets.c.id == "approval_ticket_1")
            )
            .mappings()
            .one()
        )
        item = (
            connection.execute(select(job_items).where(job_items.c.id == "job_item_approval_1"))
            .mappings()
            .one()
        )
        action_log_count = connection.execute(
            select(func.count()).select_from(approval_action_logs)
        ).scalar_one()
        audit_reasons = list(
            connection.execute(
                select(audit_logs.c.reason).where(
                    audit_logs.c.action == "task.action_token.consumed"
                )
            )
            .scalars()
            .all()
        )
    engine.dispose()
    return {
        "ticket_status": ticket["status"],
        "ticket_node": ticket["current_node"],
        "job_item_state": item["task_state"],
        "action_token": item["action_token"],
        "resume_target": item["resume_target"],
        "action_log_count": action_log_count,
        "audit_reasons": audit_reasons,
    }


def test_action_token_issued_to_consumed_then_replay_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实 FastAPI callback smoke：当前 token 首次成功，二次提交必须被拒绝。"""

    database_url = _seed_db(tmp_path, monkeypatch)
    mail_calls = _allow_verifier_and_capture_mail(monkeypatch)
    client = _client(_binding())

    first = client.post("/teams/action-callback", json={"payload": _payload()})

    assert first.status_code == 200
    assert first.json()["reason_code"] is None
    snapshot = _approval_snapshot(database_url)
    assert snapshot["ticket_status"] == "approved"
    assert snapshot["ticket_node"] == "approval_completed"
    assert snapshot["action_token"] is None
    assert snapshot["action_log_count"] == 1
    assert len(mail_calls) == 1
    assert "raw-token-should-not-leak" not in first.text

    replay = client.post("/teams/action-callback", json={"payload": _payload()})

    assert replay.status_code == 410
    assert replay.json()["reason_code"] == "replay_rejected"
    replay_snapshot = _approval_snapshot(database_url)
    assert replay_snapshot["ticket_status"] == "approved"
    assert replay_snapshot["action_log_count"] == 1


_MATRIX_JOB_TYPES = ("approval", "reconciliation", "reporting")

_LIFECYCLE_MATRIX_CASES: tuple[
    tuple[str, dict[str, object], dict[str, object], int, str | None],
    ...,
] = (
    ("issued", {}, {}, 200, None),
    ("consumed", {}, {}, 200, None),
    (
        "expired",
        {"action_expires_at": datetime.now(UTC) - timedelta(minutes=1)},
        {"expires_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()},
        410,
        "expired",
    ),
    (
        "superseded",
        {"job_state": "expired", "item_state": "expired", "superseded_by_job_id": "job_new"},
        {},
        410,
        "superseded",
    ),
    ("revoked", {"action_token": None}, {}, 410, "revoked"),
    (
        "replayed",
        {},
        {"_consumed_action_tokens": ["raw-token-should-not-leak"]},
        410,
        "replay_rejected",
    ),
    ("lock_lost", {"job_state": "running", "item_state": "running"}, {}, 410, "lock_lost"),
    (
        "wrong_actor_rejected",
        {"required_actor_ref": "user_owner_other"},
        {},
        403,
        "wrong_actor_rejected",
    ),
)


@pytest.mark.parametrize("job_type", _MATRIX_JOB_TYPES)
@pytest.mark.parametrize(
    ("token_state", "seed_overrides", "payload_overrides", "expected_status", "expected_reason"),
    _LIFECYCLE_MATRIX_CASES,
)
def test_action_token_lifecycle_state_job_type_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    job_type: str,
    token_state: str,
    seed_overrides: dict[str, object],
    payload_overrides: dict[str, object],
    expected_status: int,
    expected_reason: str | None,
) -> None:
    """8 个 action_token 生命周期状态必须分别覆盖 approval/reconciliation/reporting。"""

    database_url = _seed_db(tmp_path, monkeypatch, job_type=job_type, **seed_overrides)
    mail_calls = _allow_verifier_and_capture_mail(monkeypatch)
    client = _client(_binding())

    response = client.post(
        "/teams/action-callback",
        json={"payload": _payload(**payload_overrides)},
    )

    assert response.status_code == expected_status, (job_type, token_state)
    assert response.json()["reason_code"] == expected_reason
    assert "raw-token-should-not-leak" not in response.text

    snapshot = _approval_snapshot(database_url)
    if expected_status == 200:
        assert snapshot["ticket_status"] == "approved", (job_type, token_state)
        assert snapshot["job_item_state"] == "succeeded", (job_type, token_state)
        assert snapshot["action_token"] is None
        assert snapshot["action_log_count"] == 1
        assert len(mail_calls) == 1
        assert any(f'"job_type": "{job_type}"' in reason for reason in snapshot["audit_reasons"])
        return

    assert snapshot["ticket_status"] == "pending_owner", (job_type, token_state)
    assert snapshot["ticket_node"] == "owner_review", (job_type, token_state)
    assert snapshot["action_log_count"] == 0
    assert mail_calls == []


@pytest.mark.parametrize(
    ("scenario", "seed_overrides", "payload_overrides", "expected_status", "expected_reason"),
    [
        (
            "expired",
            {"action_expires_at": datetime.now(UTC) - timedelta(minutes=1)},
            {"expires_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()},
            410,
            "expired",
        ),
        (
            "superseded",
            {"job_state": "expired", "item_state": "expired", "superseded_by_job_id": "job_new"},
            {},
            410,
            "superseded",
        ),
        ("revoked", {"action_token": None}, {}, 410, "revoked"),
        ("lock_lost", {"job_state": "running", "item_state": "running"}, {}, 410, "lock_lost"),
        (
            "wrong_actor",
            {"required_actor_ref": "user_owner_other"},
            {},
            403,
            "wrong_actor_rejected",
        ),
        ("job_version_mismatch", {}, {"job_version": 1}, 409, "version_mismatch_rejected"),
        (
            "message_version_mismatch",
            {"message_version": 4},
            {},
            409,
            "version_mismatch_rejected",
        ),
        (
            "object_version_mismatch",
            {},
            {"object_version": "approval_ticket_v1"},
            409,
            "version_mismatch_rejected",
        ),
    ],
)
def test_action_token_rejected_lifecycle_states_do_not_mutate_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    seed_overrides: dict[str, object],
    payload_overrides: dict[str, object],
    expected_status: int,
    expected_reason: str,
) -> None:
    """所有 token 拒绝分支必须返回具体 reason_code 且不得推进审批状态。"""

    database_url = _seed_db(tmp_path, monkeypatch, **seed_overrides)
    _allow_verifier_and_capture_mail(monkeypatch)
    client = _client(_binding())

    response = client.post(
        "/teams/action-callback",
        json={"payload": _payload(**payload_overrides)},
    )

    assert response.status_code == expected_status, scenario
    assert response.json()["reason_code"] == expected_reason
    assert "invalid payload" not in response.text.lower()
    assert "raw-token-should-not-leak" not in response.text
    snapshot = _approval_snapshot(database_url)
    assert snapshot["ticket_status"] == "pending_owner"
    assert snapshot["ticket_node"] == "owner_review"
    assert snapshot["action_log_count"] == 0
