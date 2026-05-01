from __future__ import annotations

import os
from collections.abc import Mapping

import httpx
import pytest

REAL_TENANT_BRANCHES = ("approve", "reject", "request_info", "delegate", "timeout")


def test_teams_real_tenant_bot_framework_proof_v2_requires_real_activity_metadata() -> None:
    """真实租户 proof 默认跳过；开启后必须拿到 Bot Framework 真实 activity id。"""

    if os.environ.get("TEAMS_REAL_TENANT_SMOKE") != "1":
        pytest.skip("set TEAMS_REAL_TENANT_SMOKE=1 to run real Teams tenant proof v2")

    endpoint = _required_env("TEAMS_REAL_TENANT_BOT_ENDPOINT")
    bearer_token = _required_env("TEAMS_REAL_TENANT_BOT_FRAMEWORK_BEARER")
    tenant_id = _required_env("TEAMS_REAL_TENANT_ID")
    channel_id = _required_env("TEAMS_REAL_TENANT_CHANNEL_ID")
    conversation_id = _required_env("TEAMS_REAL_TENANT_CONVERSATION_ID")

    for branch in REAL_TENANT_BRANCHES:
        # 中文注释：该测试只在显式真实租户模式下运行，并直接校验 Bot Framework
        # 返回的 activity id。任何占位 tenant/channel/conversation 值都会失败，
        # 防止 Emulator 或 fake sender 被误记成真实 Teams 证据。
        response = httpx.post(
            endpoint,
            headers={
                "Authorization": f"Bearer {bearer_token}",
                "Content-Type": "application/json",
            },
            json={
                "type": "message",
                "text": f"20260420-22 real tenant proof v2: {branch}",
                "channelId": channel_id,
                "conversation": {"id": conversation_id},
                "channelData": {"tenant": {"id": tenant_id}},
            },
            timeout=20.0,
        )
        assert response.status_code == 200
        payload = _json_mapping(response)
        activity_id = str(payload.get("id") or payload.get("activityId") or "").strip()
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
    return normalized not in {
        "activity-id",
        "channel-id",
        "conversation-id",
        "placeholder",
        "tenant-id",
        "todo",
    }
