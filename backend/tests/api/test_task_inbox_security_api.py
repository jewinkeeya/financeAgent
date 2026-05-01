from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.api import task_inbox_test_utils as inbox_utils

PAST = inbox_utils.PAST
_auth_headers = inbox_utils.auth_headers
_env_database_url = inbox_utils.env_database_url
_insert_current_item = inbox_utils.insert_current_item
_insert_job = inbox_utils.insert_job
_insert_notification = inbox_utils.insert_notification
_insert_work_item = inbox_utils.insert_work_item
_json_text = inbox_utils.json_text

# 该文件只放 Inbox 权限边界回归，和基础列表/详情行为测试拆开，
# 便于高风险 review 聚焦 token、deeplink、ref_type 与过期 action 的隔离语义。
inbox_client = inbox_utils.inbox_client


def test_matching_ref_wrong_role_never_exposes_action_token(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_matching_ref_wrong_role_never_exposes_action_token
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-finance-ref",
        job_id="job-finance-ref",
        action_token="token-finance-ref",
    )
    _insert_job(
        database_url,
        job_id="job-finance-ref",
        initiator_id="user_owner_1",
        required_actor_role="finance",
        required_actor_ref="user_employee_1",
        current_job_item_id="item-finance-ref",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-finance-ref",
        job_id="job-finance-ref",
        assignee_user_id="user_employee_1",
        assignee_role="finance",
    )

    response = inbox_client.get(
        "/tasks/inbox/wi-finance-ref?ref_type=work_item&surface=desktop",
        headers=_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="desktop",
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["action_state"] == "not_allowed"
    assert payload["action_token"] is None
    assert "token-finance-ref" not in _json_text(payload)


def test_owner_with_finance_access_can_act_on_self_assigned_finance_ocr_task(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    `owner` 在 demo 权限模型中同时持有 `finance_access` 与 `ocr.confirm`，
    当 OCR finance 待确认任务已经明确分派给本人时，Task Inbox 必须按
    finance capability 放行 action token。这个断言守住用户现场问题：不能只因为
    审计角色名是 owner，就把本人待处理的 OCR confirm_fields 任务降级成 not_allowed。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-owner-finance-confirm",
        job_id="job-owner-finance-confirm",
        action_token="token-owner-finance-confirm",
    )
    _insert_job(
        database_url,
        job_id="job-owner-finance-confirm",
        initiator_id="user_owner_1",
        required_actor_role="finance",
        required_actor_ref="user_owner_1",
        current_job_item_id="item-owner-finance-confirm",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-owner-finance-confirm",
        job_id="job-owner-finance-confirm",
        assignee_user_id="user_owner_1",
        assignee_role="finance",
        summary="Confirm OCR candidate fields",
    )

    response = inbox_client.get(
        "/tasks/inbox/wi-owner-finance-confirm?ref_type=work_item&surface=desktop",
        headers=_auth_headers(
            actor_id="user_owner_1",
            role="owner",
            channel="desktop",
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["action_state"] == "actionable"
    assert payload["action_token"] == "token-owner-finance-confirm"
    assert payload["required_actor_role"] == "finance"


def test_non_owner_teams_cannot_receive_owner_desktop_deeplink(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_non_owner_teams_cannot_receive_owner_desktop_deeplink
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-owner-action",
        job_id="job-owner-action",
        action_token="token-owner-action",
    )
    _insert_job(
        database_url,
        job_id="job-owner-action",
        source_channel="team_bot",
        initiator_id="user_employee_1",
        required_actor_role="owner",
        required_actor_ref="user_owner_1",
        current_job_item_id="item-owner-action",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-owner-action",
        job_id="job-owner-action",
        assignee_user_id="user_owner_1",
        assignee_role="owner",
        deeplink_url="/app/tasks/owner-action",
    )
    _insert_notification(
        database_url,
        notification_id="notif-owner-to-employee",
        job_id="job-owner-action",
        recipient_id="user_employee_1",
        channel="team_bot",
        required_actor_role="owner",
        deeplink_url="/app/tasks/owner-action",
        summary="Owner will handle this task",
    )

    employee_response = inbox_client.get(
        "/tasks/inbox?surface=teams",
        headers=_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert employee_response.status_code == 200
    employee_item = employee_response.json()["items"][0]
    assert employee_item["action_token"] is None
    assert employee_item["deeplink_url"] is None
    assert employee_item["latest_deeplink_url"] is None
    assert "token-owner-action" not in _json_text(employee_item)

    owner_response = inbox_client.get(
        "/tasks/inbox?surface=teams",
        headers=_auth_headers(
            actor_id="user_owner_1",
            role="owner",
            channel="team_bot",
        ),
    )

    assert owner_response.status_code == 200
    owner_item = owner_response.json()["items"][0]
    assert owner_item["action_state"] == "actionable"
    assert owner_item["action_token"] == "token-owner-action"
    assert owner_item["deeplink_url"] == "/app/tasks/owner-action"
    assert owner_item["latest_deeplink_url"] == "/app/tasks/owner-action"


def test_work_item_ref_type_resolves_current_visible_task(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_work_item_ref_type_resolves_current_visible_task
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-work-ref",
        job_id="job-work-ref",
        action_token="token-work-ref",
    )
    _insert_job(
        database_url,
        job_id="job-work-ref",
        initiator_id="user_finance_1",
        required_actor_role="finance",
        required_actor_ref="user_finance_1",
        current_job_item_id="item-work-ref",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-work-ref",
        job_id="job-work-ref",
        assignee_user_id="user_finance_1",
        assignee_role="finance",
    )

    response = inbox_client.get(
        "/tasks/inbox/wi-work-ref?ref_type=work_item&surface=desktop",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["item_ref_type"] == "work_item"
    assert payload["work_item_id"] == "wi-work-ref"
    assert payload["action_state"] == "actionable"
    assert payload["action_token"] == "token-work-ref"


def test_expired_current_action_is_readable_without_token(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_expired_current_action_is_readable_without_token
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-expired-action",
        job_id="job-expired-action",
        action_token="token-expired-action",
        action_expires_at=PAST,
    )
    _insert_job(
        database_url,
        job_id="job-expired-action",
        initiator_id="user_finance_1",
        required_actor_role="finance",
        required_actor_ref="user_finance_1",
        current_job_item_id="item-expired-action",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-expired-action",
        job_id="job-expired-action",
        assignee_user_id="user_finance_1",
        assignee_role="finance",
    )

    detail_response = inbox_client.get(
        "/tasks/inbox/wi-expired-action?ref_type=work_item&surface=desktop",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )
    list_response = inbox_client.get(
        "/tasks/inbox?surface=desktop",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert detail_response.status_code == 200
    assert detail_response.json()["action_state"] == "expired"
    assert detail_response.json()["action_token"] is None
    assert "token-expired-action" not in _json_text(detail_response.json())
    assert list_response.status_code == 200
    assert list_response.json()["items"][0]["action_state"] == "expired"
    assert list_response.json()["items"][0]["action_token"] is None


def test_surface_query_must_match_authenticated_channel_for_owner_actions(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_surface_query_must_match_authenticated_channel_for_owner_actions
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-owner-channel",
        job_id="job-owner-channel",
        action_token="token-owner-channel",
    )
    _insert_job(
        database_url,
        job_id="job-owner-channel",
        source_channel="team_bot",
        initiator_id="user_employee_1",
        required_actor_role="owner",
        required_actor_ref="user_owner_1",
        current_job_item_id="item-owner-channel",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-owner-channel",
        job_id="job-owner-channel",
        assignee_user_id="user_owner_1",
        assignee_role="owner",
        deeplink_url="/app/tasks/owner-channel",
    )

    desktop_mismatch_response = inbox_client.get(
        "/tasks/inbox?surface=teams",
        headers=_auth_headers(
            actor_id="user_owner_1",
            role="owner",
            channel="desktop",
        ),
    )
    teams_mismatch_response = inbox_client.get(
        "/tasks/inbox?surface=desktop",
        headers=_auth_headers(
            actor_id="user_owner_1",
            role="owner",
            channel="team_bot",
        ),
    )

    assert desktop_mismatch_response.status_code == 400
    assert teams_mismatch_response.status_code == 400
    assert "token-owner-channel" not in desktop_mismatch_response.text
    assert "/app/tasks/owner-channel" not in teams_mismatch_response.text
