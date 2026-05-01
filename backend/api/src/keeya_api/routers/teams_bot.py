"""Teams Bot webhook 路由。

该路由只承接 Teams/Bot Connector 发来的 HTTP 活动，并把具体业务编排委托给
`keeya_api.teams.bot_runtime`；它不直接操作数据库，也不把 Bot 发送逻辑写进
FastAPI handler。
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, HTTPException, status

from keeya_api.teams.bot_runtime import handle_teams_bot_activity
from keeya_teams_bot.transport import TeamsBotTransportError

router = APIRouter(prefix="/teams/bot", tags=["teams-bot"])
logger = logging.getLogger(__name__)


@router.get("/messages")
def teams_bot_webhook_health() -> dict[str, str]:
    """返回当前 Teams Bot webhook 健康状态。"""

    return {"status": "ok"}


@router.post("/messages")
async def teams_bot_messages(activity: dict[str, Any]) -> dict[str, str]:
    """接收一条 Teams Bot 活动并尽量给出用户可见回复。"""

    log_payload = _build_webhook_log_payload(activity)
    # 中文注释：Teams Bot 排障首先要知道请求是否真的打进了 FastAPI。
    # 这里只记录 Connector 元数据，不记录用户输入正文，避免把聊天内容写入控制台日志。
    logger.info("teams_bot_webhook_received %s", log_payload)
    try:
        await handle_teams_bot_activity(activity)
    except TeamsBotTransportError as exc:
        logger.warning(
            "teams_bot_webhook_transport_failed %s",
            {
                **log_payload,
                "error": str(exc),
            },
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return {"status": "accepted"}


def _build_webhook_log_payload(activity: Mapping[str, Any]) -> dict[str, str | None]:
    conversation = _mapping_or_empty(activity.get("conversation"))
    sender = _mapping_or_empty(activity.get("from"))
    recipient = _mapping_or_empty(activity.get("recipient"))
    channel_data = _mapping_or_empty(activity.get("channelData"))
    tenant = _mapping_or_empty(channel_data.get("tenant"))
    return {
        "activity_id": _string_or_none(activity.get("id")),
        "activity_type": _string_or_none(activity.get("type")),
        "channel_id": _string_or_none(activity.get("channelId")),
        "conversation_id": _string_or_none(conversation.get("id")),
        "sender_id": _string_or_none(sender.get("id")),
        "recipient_id": _string_or_none(recipient.get("id")),
        "service_url": _string_or_none(activity.get("serviceUrl")),
        "tenant_id": _string_or_none(tenant.get("id")),
        "text_hash": _text_hash_or_none(activity.get("text")),
    }


def _mapping_or_empty(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _string_or_none(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _text_hash_or_none(value: object) -> str | None:
    text = _string_or_none(value)
    if text is None:
        return None
    # 中文注释：诊断重复 webhook 时只需要确认两条消息正文是否一致，
    # 控制台不输出原始聊天内容，因此这里只记录短 hash。
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
