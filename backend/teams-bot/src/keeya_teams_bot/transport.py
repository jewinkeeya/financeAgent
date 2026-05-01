"""Teams Bot 出站消息传输层。

该模块负责把 Bot 回复文本发回 Teams Connector。这里不依赖已弃用的 Bot
Framework SDK，而是直接按 Bot Connector 的 client-credentials 方式申请
token 并投递消息，保持当前 FastAPI 代码栈可控、轻量且容易测试。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from os import environ
from urllib.parse import urlparse

import httpx

BOT_FRAMEWORK_SCOPE = "https://api.botframework.com/.default"
BOT_FRAMEWORK_DEFAULT_AUTHORITY = "botframework.com"
BOT_FRAMEWORK_TOKEN_URL_TEMPLATE = "https://login.microsoftonline.com/{authority}/oauth2/v2.0/token"
BOT_FRAMEWORK_TENANT_ID_ENV = "KEEYA_TEAMS_BOT_TENANT_ID"
TEAMS_ATTACHMENT_ALLOWED_HOSTS_ENV = "KEEYA_TEAMS_ATTACHMENT_ALLOWED_HOSTS"
ADAPTIVE_CARD_CONTENT_TYPE = "application/vnd.microsoft.card.adaptive"
TOKEN_REFRESH_SKEW = timedelta(minutes=2)
DEFAULT_HTTP_TIMEOUT_SECONDS = 10.0
DEFAULT_ATTACHMENT_ALLOWED_HOST_SUFFIXES = (
    ".1drv.ms",
    ".office.com",
    ".office.net",
    ".onedrive.com",
    ".sharepoint.com",
    ".teams.microsoft.com",
    ".trafficmanager.net",
)


class TeamsBotTransportError(RuntimeError):
    """表示 Teams Bot 出站投递无法完成。"""


class TeamsBotAttachmentDownloadError(TeamsBotTransportError):
    """表示 Teams 附件无法安全下载或不满足上传边界。"""


@dataclass(slots=True)
class _ConnectorAccessToken:
    authority: str
    access_token: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class TeamsBotStreamHandle:
    """Teams streaming activity handle returned by the initial typing activity."""

    stream_id: str
    sequence: int


@dataclass(frozen=True, slots=True)
class TeamsDownloadedAttachment:
    """从 Teams 附件 URL 下载到的原始字节与响应 MIME。"""

    content: bytes
    content_type: str | None


_connector_access_token: _ConnectorAccessToken | None = None
_connector_token_lock = asyncio.Lock()


async def send_bot_message(
    *,
    conversation_id: str,
    service_url: str,
    text: str,
    bot_id: str | None,
    tenant_id: str | None = None,
    recipient_id: str | None = None,
    reply_to_id: str | None = None,
) -> str | None:
    """把一条最小消息活动发回 Teams Connector。"""

    resolved_bot_id = bot_id or environ.get("KEEYA_TEAMS_BOT_ID", "").strip()
    if not resolved_bot_id:
        raise TeamsBotTransportError("KEEYA_TEAMS_BOT_ID is required to send bot replies")

    access_token = await _get_connector_access_token(tenant_id=tenant_id)
    payload: dict[str, object] = {
        "type": "message",
        "text": text,
        "from": {"id": resolved_bot_id},
        "conversation": {"id": conversation_id},
    }
    if recipient_id is not None:
        payload["recipient"] = {"id": recipient_id}
    if reply_to_id is not None:
        payload["replyToId"] = reply_to_id

    # 中文注释：当前只实现 personal chat 的最小回复，不在这里引入 card/action
    # 语义；后续 Adaptive Card 可沿用同一 Connector token / POST 边界扩展 attachment。
    endpoint = f"{service_url.rstrip('/')}/v3/conversations/{conversation_id}/activities"
    headers = {"Authorization": f"Bearer {access_token}"}

    async with httpx.AsyncClient(timeout=DEFAULT_HTTP_TIMEOUT_SECONDS) as client:
        response = await client.post(endpoint, headers=headers, json=payload)

    if response.status_code >= 400:
        raise TeamsBotTransportError(
            f"connector send failed with status {response.status_code}: {response.text}"
        )
    try:
        response_payload = response.json()
    except ValueError:
        return None
    if not isinstance(response_payload, dict):
        return None
    return _string_or_none(response_payload.get("id"))


async def send_bot_card_message(
    *,
    conversation_id: str,
    service_url: str,
    summary: str,
    card: Mapping[str, object],
    bot_id: str | None,
    tenant_id: str | None = None,
    recipient_id: str | None = None,
    reply_to_id: str | None = None,
) -> str | None:
    """把一张 Teams Adaptive Card 发回 Bot Connector。

    中文注释：
    只有需要用户操作或展示结构化任务动作的回复才应走 Adaptive Card。
    普通上传受理、格式提示、聊天文本仍应使用 `send_bot_message`。这里刻意
    只设置 `summary` 和 `attachments`，不设置 `text` 字段，避免真正的操作
    卡片在 Teams 客户端上方再渲染一段普通文本。
    """

    resolved_bot_id = bot_id or environ.get("KEEYA_TEAMS_BOT_ID", "").strip()
    if not resolved_bot_id:
        raise TeamsBotTransportError("KEEYA_TEAMS_BOT_ID is required to send bot replies")

    payload: dict[str, object] = {
        "type": "message",
        "summary": summary,
        "from": {"id": resolved_bot_id},
        "conversation": {"id": conversation_id},
        "attachments": [
            {
                "contentType": ADAPTIVE_CARD_CONTENT_TYPE,
                "content": dict(card),
            }
        ],
    }
    if recipient_id is not None:
        payload["recipient"] = {"id": recipient_id}
    if reply_to_id is not None:
        payload["replyToId"] = reply_to_id

    response_payload = await _post_connector_activity(
        conversation_id=conversation_id,
        service_url=service_url,
        tenant_id=tenant_id,
        payload=payload,
    )
    return _string_or_none(response_payload.get("id"))


async def update_bot_card_message(
    *,
    conversation_id: str,
    service_url: str,
    activity_id: str,
    summary: str,
    card: Mapping[str, object],
    bot_id: str | None,
    tenant_id: str | None = None,
    recipient_id: str | None = None,
) -> str | None:
    """更新一张已经发出的 Teams Adaptive Card。

    中文注释：
    OCR/checker 完成后，用户期望看到的是“同一张卡片内容变化”，而不是聊天里再冒出
    一张新的审批卡。Bot Connector 对应的语义是 PUT update activity，因此这里
    单独暴露 update helper，避免上层继续误用 replyToId + POST 伪装成“刷新”。
    """

    resolved_activity_id = _string_or_none(activity_id)
    if resolved_activity_id is None:
        raise TeamsBotTransportError("activity_id is required to update bot cards")

    resolved_bot_id = bot_id or environ.get("KEEYA_TEAMS_BOT_ID", "").strip()
    if not resolved_bot_id:
        raise TeamsBotTransportError("KEEYA_TEAMS_BOT_ID is required to send bot replies")

    payload: dict[str, object] = {
        "id": resolved_activity_id,
        "type": "message",
        "summary": summary,
        "from": {"id": resolved_bot_id},
        "conversation": {"id": conversation_id},
        "attachments": [
            {
                "contentType": ADAPTIVE_CARD_CONTENT_TYPE,
                "content": dict(card),
            }
        ],
    }
    if recipient_id is not None:
        payload["recipient"] = {"id": recipient_id}

    response_payload = await _put_connector_activity(
        conversation_id=conversation_id,
        service_url=service_url,
        tenant_id=tenant_id,
        activity_id=resolved_activity_id,
        payload=payload,
    )
    return _string_or_none(response_payload.get("id")) or resolved_activity_id


async def start_bot_message_stream(
    *,
    conversation_id: str,
    service_url: str,
    text: str,
    bot_id: str | None,
    tenant_id: str | None = None,
    recipient_id: str | None = None,
    reply_to_id: str | None = None,
) -> TeamsBotStreamHandle:
    """Start a Teams streaming response with an informative typing activity."""

    payload = _build_connector_activity_payload(
        activity_type="typing",
        conversation_id=conversation_id,
        text=text,
        bot_id=bot_id,
        recipient_id=recipient_id,
        reply_to_id=reply_to_id,
        stream_info={
            "streamType": "informative",
            "streamSequence": 1,
        },
    )
    response_payload = await _post_connector_activity(
        conversation_id=conversation_id,
        service_url=service_url,
        tenant_id=tenant_id,
        payload=payload,
    )
    stream_id = _string_or_none(response_payload.get("id"))
    if stream_id is None:
        raise TeamsBotTransportError("connector stream start response missing id")
    return TeamsBotStreamHandle(stream_id=stream_id, sequence=1)


async def continue_bot_message_stream(
    *,
    conversation_id: str,
    service_url: str,
    text: str,
    bot_id: str | None,
    tenant_id: str | None,
    stream_id: str,
    sequence: int,
) -> None:
    """Send a cumulative streaming update to Teams."""

    payload = _build_connector_activity_payload(
        activity_type="typing",
        conversation_id=conversation_id,
        text=text,
        bot_id=bot_id,
        stream_info={
            "streamType": "streaming",
            "streamId": stream_id,
            "streamSequence": sequence,
        },
    )
    await _post_connector_activity(
        conversation_id=conversation_id,
        service_url=service_url,
        tenant_id=tenant_id,
        payload=payload,
    )


async def finish_bot_message_stream(
    *,
    conversation_id: str,
    service_url: str,
    text: str,
    bot_id: str | None,
    tenant_id: str | None,
    stream_id: str,
) -> str | None:
    """Finish a Teams streaming response with the final message activity."""

    payload = _build_connector_activity_payload(
        activity_type="message",
        conversation_id=conversation_id,
        text=text,
        bot_id=bot_id,
        stream_info={
            "streamType": "final",
            "streamId": stream_id,
        },
    )
    response_payload = await _post_connector_activity(
        conversation_id=conversation_id,
        service_url=service_url,
        tenant_id=tenant_id,
        payload=payload,
    )
    return _string_or_none(response_payload.get("id"))


async def download_teams_attachment(
    *,
    download_url: str,
    tenant_id: str | None,
    max_bytes: int,
) -> TeamsDownloadedAttachment:
    """下载用户发给 Teams Bot 的附件，并在写入 source_file 前执行安全边界。

    中文注释：Teams webhook 本身只给 opaque URL，不能把它当作可信本地文件。
    这里先限制 HTTPS 与允许的 Microsoft/租户文件域名，再使用 Bot Connector token
    获取内容，并在读取前后都检查大小，避免未授权 URL、SSRF 或超限附件进入
    `source_files` 持久化边界。
    """

    _assert_attachment_url_allowed(download_url)
    access_token = await _get_connector_access_token(tenant_id=tenant_id)
    headers = {"Authorization": f"Bearer {access_token}"}

    async with httpx.AsyncClient(timeout=DEFAULT_HTTP_TIMEOUT_SECONDS) as client:
        response = await client.get(download_url, headers=headers)

    if response.status_code >= 400:
        raise TeamsBotAttachmentDownloadError(
            "teams attachment download failed with status "
            f"{response.status_code}: {response.text}"
        )

    declared_size = _parse_content_length(response.headers.get("content-length"))
    if declared_size is not None and declared_size > max_bytes:
        raise TeamsBotAttachmentDownloadError("teams attachment exceeds maximum allowed size")

    content = bytes(response.content)
    if len(content) > max_bytes:
        raise TeamsBotAttachmentDownloadError("teams attachment exceeds maximum allowed size")
    if not content:
        raise TeamsBotAttachmentDownloadError("teams attachment is empty")
    content_type = _string_or_none(response.headers.get("content-type"))
    return TeamsDownloadedAttachment(
        content=content,
        content_type=content_type.split(";", 1)[0].strip().lower() if content_type else None,
    )


async def _get_connector_access_token(*, tenant_id: str | None = None) -> str:
    global _connector_access_token

    now = datetime.now(UTC)
    authority = _resolve_connector_token_authority(tenant_id)
    cached_token = _connector_access_token
    if (
        cached_token is not None
        and cached_token.authority == authority
        and cached_token.expires_at - TOKEN_REFRESH_SKEW > now
    ):
        return cached_token.access_token

    async with _connector_token_lock:
        cached_token = _connector_access_token
        if (
            cached_token is not None
            and cached_token.authority == authority
            and cached_token.expires_at - TOKEN_REFRESH_SKEW > now
        ):
            return cached_token.access_token

        app_id = environ.get("KEEYA_TEAMS_BOT_ID", "").strip()
        app_password = environ.get("KEEYA_TEAMS_BOT_APP_PASSWORD", "").strip()
        if not app_id or not app_password:
            raise TeamsBotTransportError(
                "KEEYA_TEAMS_BOT_ID and KEEYA_TEAMS_BOT_APP_PASSWORD are required for bot replies"
            )

        async with httpx.AsyncClient(timeout=DEFAULT_HTTP_TIMEOUT_SECONDS) as client:
            response = await client.post(
                BOT_FRAMEWORK_TOKEN_URL_TEMPLATE.format(authority=authority),
                data={
                    "grant_type": "client_credentials",
                    "client_id": app_id,
                    "client_secret": app_password,
                    "scope": BOT_FRAMEWORK_SCOPE,
                },
            )

        if response.status_code >= 400:
            raise TeamsBotTransportError(
                "connector token request failed with status "
                f"{response.status_code}: {response.text}"
            )

        payload = response.json()
        access_token = str(payload.get("access_token") or "").strip()
        expires_in = int(payload.get("expires_in") or 3600)
        if not access_token:
            raise TeamsBotTransportError("connector token response missing access_token")

        _connector_access_token = _ConnectorAccessToken(
            authority=authority,
            access_token=access_token,
            expires_at=now + timedelta(seconds=expires_in),
        )
        return access_token


def _build_connector_activity_payload(
    *,
    activity_type: str,
    conversation_id: str,
    text: str,
    bot_id: str | None,
    stream_info: Mapping[str, object],
    recipient_id: str | None = None,
    reply_to_id: str | None = None,
) -> dict[str, object]:
    resolved_bot_id = bot_id or environ.get("KEEYA_TEAMS_BOT_ID", "").strip()
    if not resolved_bot_id:
        raise TeamsBotTransportError("KEEYA_TEAMS_BOT_ID is required to send bot replies")
    payload: dict[str, object] = {
        "type": activity_type,
        "text": text,
        "from": {"id": resolved_bot_id},
        "conversation": {"id": conversation_id},
        "entities": [
            {
                "type": "streamInfo",
                **dict(stream_info),
            }
        ],
    }
    if recipient_id is not None:
        payload["recipient"] = {"id": recipient_id}
    if reply_to_id is not None:
        payload["replyToId"] = reply_to_id
    return payload


async def _post_connector_activity(
    *,
    conversation_id: str,
    service_url: str,
    tenant_id: str | None,
    payload: Mapping[str, object],
) -> dict[str, object]:
    return await _request_connector_activity(
        method="post",
        conversation_id=conversation_id,
        service_url=service_url,
        tenant_id=tenant_id,
        activity_id=None,
        payload=payload,
    )


async def _put_connector_activity(
    *,
    conversation_id: str,
    service_url: str,
    tenant_id: str | None,
    activity_id: str,
    payload: Mapping[str, object],
) -> dict[str, object]:
    return await _request_connector_activity(
        method="put",
        conversation_id=conversation_id,
        service_url=service_url,
        tenant_id=tenant_id,
        activity_id=activity_id,
        payload=payload,
    )


async def _request_connector_activity(
    *,
    method: str,
    conversation_id: str,
    service_url: str,
    tenant_id: str | None,
    activity_id: str | None,
    payload: Mapping[str, object],
) -> dict[str, object]:
    # 中文注释：
    # send/update 都走同一套 token、endpoint 和错误处理边界，只差 HTTP method
    # 与是否带 activity_id。把公共逻辑收口到这里，避免 POST / PUT 两条路径
    # 在 headers、状态码处理或 JSON 序列化上逐渐漂移。
    access_token = await _get_connector_access_token(tenant_id=tenant_id)
    endpoint = f"{service_url.rstrip('/')}/v3/conversations/{conversation_id}/activities"
    if activity_id is not None:
        endpoint = f"{endpoint}/{activity_id}"
    headers = {"Authorization": f"Bearer {access_token}"}

    async with httpx.AsyncClient(timeout=DEFAULT_HTTP_TIMEOUT_SECONDS) as client:
        request_method = getattr(client, method)
        response = await request_method(endpoint, headers=headers, json=dict(payload))

    if response.status_code >= 400:
        raise TeamsBotTransportError(
            f"connector send failed with status {response.status_code}: {response.text}"
        )
    try:
        response_payload = response.json()
    except ValueError:
        return {}
    return response_payload if isinstance(response_payload, dict) else {}


def _resolve_connector_token_authority(tenant_id: str | None) -> str:
    # 中文注释：Azure Bot single-tenant 配置下，Bot Connector 只接受租户 authority
    # 换出的 token；旧版 multi-tenant Bot 仍使用 botframework.com。优先采用真实
    # Teams 活动携带的 tenant id，其次允许本地 env 覆盖，最后回退旧默认值。
    return (
        _string_or_none(tenant_id)
        or _string_or_none(environ.get(BOT_FRAMEWORK_TENANT_ID_ENV))
        or BOT_FRAMEWORK_DEFAULT_AUTHORITY
    )


def _assert_attachment_url_allowed(download_url: str) -> None:
    parsed = urlparse(download_url)
    hostname = (parsed.hostname or "").casefold()
    if parsed.scheme != "https" or not hostname:
        raise TeamsBotAttachmentDownloadError("teams attachment download url must be https")
    if not _is_allowed_attachment_host(hostname):
        raise TeamsBotAttachmentDownloadError("teams attachment download host is not allowed")


def _is_allowed_attachment_host(hostname: str) -> bool:
    for allowed in _attachment_allowed_hosts():
        if allowed.startswith(".") and hostname.endswith(allowed):
            return True
        if hostname == allowed:
            return True
    return False


def _attachment_allowed_hosts() -> tuple[str, ...]:
    env_hosts = tuple(
        host.strip().casefold()
        for host in environ.get(TEAMS_ATTACHMENT_ALLOWED_HOSTS_ENV, "").split(",")
        if host.strip()
    )
    return (*DEFAULT_ATTACHMENT_ALLOWED_HOST_SUFFIXES, *env_hosts)


def _parse_content_length(value: object) -> int | None:
    text = _string_or_none(value)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _string_or_none(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None
