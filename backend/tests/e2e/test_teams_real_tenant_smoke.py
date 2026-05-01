from __future__ import annotations

import os
from collections.abc import Mapping

import httpx
import pytest


def test_teams_real_tenant_bot_framework_send_activity_smoke() -> None:
    """真实租户 smoke 默认跳过；开启后必须调用真实 Bot Framework endpoint。"""

    if os.environ.get("TEAMS_REAL_TENANT_SMOKE") != "1":
        pytest.skip("set TEAMS_REAL_TENANT_SMOKE=1 to run real Teams tenant smoke")

    endpoint = _required_env("TEAMS_REAL_TENANT_BOT_ENDPOINT")
    bearer_token = _required_env("TEAMS_REAL_TENANT_BOT_FRAMEWORK_BEARER")
    tenant_id = _required_env("TEAMS_REAL_TENANT_ID")
    channel_id = _required_env("TEAMS_REAL_TENANT_CHANNEL_ID")
    conversation_id = _required_env("TEAMS_REAL_TENANT_CONVERSATION_ID")

    for index, branch in enumerate(("approve", "reject", "request_info"), start=1):
        response = httpx.post(
            endpoint,
            headers={
                "Authorization": f"Bearer {bearer_token}",
                "Content-Type": "application/json",
            },
            json={
                "type": "message",
                "text": f"20260419-17 real tenant smoke {index}: {branch}",
                "channelId": channel_id,
                "conversation": {"id": conversation_id},
                "channelData": {"tenant": {"id": tenant_id}},
            },
            timeout=20.0,
        )

        assert response.status_code == 200
        body = _json_mapping(response)
        activity_id = str(body.get("id") or body.get("activityId") or "").strip()
        assert _looks_real(tenant_id)
        assert _looks_real(channel_id)
        assert _looks_real(conversation_id)
        assert _looks_real(activity_id)


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        pytest.skip(f"missing real Teams tenant env: {name}")
    return value


def _json_mapping(response: httpx.Response) -> Mapping[str, object]:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, Mapping) else {}


def _looks_real(value: str) -> bool:
    normalized = value.strip().lower()
    if not normalized:
        return False
    return normalized not in {"placeholder", "todo", "tenant-id", "conversation-id", "activity-id"}
