from __future__ import annotations

from fastapi.testclient import TestClient

from tests.api import task_inbox_test_utils as inbox_utils

_auth_headers = inbox_utils.auth_headers
_env_database_url = inbox_utils.env_database_url
_insert_current_item = inbox_utils.insert_current_item
_insert_job = inbox_utils.insert_job
_insert_notification = inbox_utils.insert_notification
_insert_work_item = inbox_utils.insert_work_item
_json_text = inbox_utils.json_text
inbox_client = inbox_utils.inbox_client


def test_expired_task_detail_does_not_expose_old_action_token_or_prompt_ref(
    inbox_client: TestClient,
    monkeypatch,
) -> None:
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-expired-current",
        job_id="job-expired-deadline",
        task_state="expired",
        action_token="token-expired-current",
    )
    _insert_job(
        database_url,
        job_id="job-expired-deadline",
        initiator_id="user_finance_1",
        required_actor_role=None,
        required_actor_ref=None,
        task_state="expired",
        verification_status="pending",
        current_job_item_id="item-expired-current",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-expired-deadline",
        job_id="job-expired-deadline",
        assignee_user_id="user_finance_1",
        assignee_role="finance",
        closed_at=inbox_utils.PAST,
        summary="Closed deadline task",
    )
    _insert_notification(
        database_url,
        notification_id="notif-expired-deadline",
        job_id="job-expired-deadline",
        recipient_id="user_finance_1",
        channel="desktop",
        event_type="expired",
        task_state="expired",
        summary="Existing expired summary",
        next_action=None,
        required_actor_role=None,
        message_version=2,
    )

    headers = _auth_headers(
        actor_id="user_finance_1",
        role="finance",
        channel="desktop",
    )
    detail_response = inbox_client.get(
        "/tasks/inbox/job-expired-deadline?ref_type=job&surface=desktop",
        headers=headers,
    )
    list_response = inbox_client.get("/tasks/inbox?surface=desktop", headers=headers)

    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail["job_state"] == "expired"
    assert detail["action_state"] == "expired"
    assert detail["action_token"] is None
    assert detail["display_summary"] == "Existing expired summary"
    assert "token-expired-current" not in _json_text(detail)
    assert "prompt_manifest:" not in _json_text(detail)

    assert list_response.status_code == 200
    assert list_response.json()["items"] == []
