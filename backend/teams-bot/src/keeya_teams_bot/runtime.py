"""Teams Bot 活动规范化与默认回复构造。

该模块只负责把 Bot Framework/Teams 发来的活动压缩成项目真正需要的最小
结构，并生成 Tasks-first 的默认回复文案；它不直接访问数据库，也不承担
HTTP 发送细节，保证 API 路由和传输层可以独立演进。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
from typing import Any

from keeya_teams_bot.auth import normalize_conversation_reference

SUPPORTED_TEAMS_ACTIVITY_TYPES = {"message", "conversationUpdate"}
TEAMS_FILE_DOWNLOAD_INFO_CONTENT_TYPE = "application/vnd.microsoft.teams.file.download.info"
SUPPORTED_TEAMS_ATTACHMENT_MIME_TYPES = frozenset(
    {
        "application/csv",
        "application/ofx",
        "application/pdf",
        "application/x-ofx",
        "image/heic",
        "image/heif",
        "image/jpeg",
        "image/jpg",
        "image/png",
        "text/csv",
        "text/ofx",
    }
)
_FILE_TYPE_TO_MIME_TYPE = {
    # 中文注释：Teams file.download.info 只给 `fileType` 时，需要先还原成
    # source_file intake 可识别的 MIME；CSV/OFX 仍会在后端按内容和后缀二次校验。
    "csv": "text/csv",
    "heic": "image/heic",
    "heif": "image/heif",
    "jpeg": "image/jpeg",
    "jpg": "image/jpeg",
    "ofx": "application/x-ofx",
    "pdf": "application/pdf",
    "png": "image/png",
}


@dataclass(frozen=True, slots=True)
class TeamsBotAttachment:
    """Teams 用户消息中可被当前产品当作上传源文件处理的附件。"""

    name: str
    download_url: str
    declared_mime_type: str
    source_content_type: str


@dataclass(frozen=True, slots=True)
class TeamsBotTurn:
    """当前 webhook 真正消费的一次 Teams 活动快照。"""

    activity_id: str | None
    reply_to_id: str | None
    activity_type: str
    bot_id: str | None
    conversation_id: str
    service_url: str
    teams_object_id: str | None
    teams_tenant_id: str | None
    teams_user_id: str
    teams_user_name: str | None
    locale: str | None
    text: str | None
    submitted_value: dict[str, object] | None
    attachments: tuple[TeamsBotAttachment, ...]
    attachment_count: int


def parse_teams_bot_turn(activity_payload: Mapping[str, Any]) -> TeamsBotTurn | None:
    """把原始 Teams 活动解析成当前项目需要的最小 turn 模型。

    这里刻意只接受 `msteams` 渠道和当前会消费的活动类型，避免把未知字段、
    其它 Bot Framework 渠道或后续扩展事件直接当成稳定业务输入。
    """

    activity_type = _string_or_none(activity_payload.get("type"))
    if activity_type not in SUPPORTED_TEAMS_ACTIVITY_TYPES:
        return None

    channel_id = _string_or_none(activity_payload.get("channelId"))
    if channel_id != "msteams":
        return None

    service_url = _string_or_none(activity_payload.get("serviceUrl"))
    conversation = _mapping_or_empty(activity_payload.get("conversation"))
    sender = _mapping_or_empty(activity_payload.get("from"))
    recipient = _mapping_or_empty(activity_payload.get("recipient"))
    channel_data = _mapping_or_empty(activity_payload.get("channelData"))
    tenant = _mapping_or_empty(channel_data.get("tenant"))

    conversation_id = _string_or_none(conversation.get("id"))
    teams_user_id = _string_or_none(sender.get("id"))
    if service_url is None or conversation_id is None or teams_user_id is None:
        return None

    attachments, attachment_count = parse_teams_message_attachments(
        activity_payload.get("attachments")
    )
    return TeamsBotTurn(
        activity_id=_string_or_none(activity_payload.get("id")),
        reply_to_id=_string_or_none(activity_payload.get("replyToId")),
        activity_type=activity_type,
        bot_id=_string_or_none(recipient.get("id")),
        conversation_id=conversation_id,
        service_url=service_url,
        teams_object_id=_string_or_none(sender.get("aadObjectId")),
        teams_tenant_id=_string_or_none(tenant.get("id")),
        teams_user_id=teams_user_id,
        teams_user_name=_string_or_none(sender.get("name")),
        # 中文注释：
        # Teams/Bot Framework 活动会把用户语言放在 `locale` 一类字段里。审批卡初次创建时
        # 如果这里不把语言收进 turn，后续 attachment -> approval_intake 的 payload 就拿不到
        # locale，最终只能回落到默认中文；卡片刷新链路即使已经支持 i18n，也会因为草稿最初
        # 被持久化成中文而始终无法生效。
        locale=_activity_locale(activity_payload, channel_data=channel_data),
        text=normalize_teams_message_text(activity_payload.get("text")),
        submitted_value=_mapping_or_none(activity_payload.get("value")),
        attachments=attachments,
        attachment_count=attachment_count,
    )


def build_turn_conversation_reference(turn: TeamsBotTurn) -> dict[str, str]:
    """把当前 turn 转回项目统一使用的最小 conversation reference 结构。"""

    return normalize_conversation_reference(
        {
            "serviceUrl": turn.service_url,
            "conversation": {"id": turn.conversation_id},
            "bot": {"id": turn.bot_id or ""},
        }
    )


def build_tasks_first_reply(
    *,
    public_web_base_url: str | None,
    has_active_binding: bool,
) -> str:
    """生成当前 Demo 阶段统一的 Tasks-first 默认回复。

    PRD 明确要求 Teams Personal Tab 以 My Tasks 为主入口，因此默认回复只引导
    到 Tasks 和 Settings，不再把 desktop dashboard 语义带进 Teams 对话入口。
    """

    tasks_url = build_public_web_url(public_web_base_url, "/teams/tasks")
    settings_url = build_public_web_url(public_web_base_url, "/teams/settings")

    if has_active_binding:
        return (
            "Keeya is connected. Open your Tasks tab to review pending work: "
            f"{tasks_url}\n"
            f"Settings stay available here: {settings_url}"
        )

    return (
        "Keeya received your message, but this Teams account is not linked yet. "
        "Ask your admin to finish Teams sync, then open Tasks: "
        f"{tasks_url}"
    )


def build_public_web_url(public_web_base_url: str | None, path: str) -> str:
    """根据公开 Web 域名拼装可直接发给 Teams 用户的绝对链接。"""

    base_url = (public_web_base_url or "").strip().rstrip("/")
    normalized_path = path if path.startswith("/") else f"/{path}"
    return f"{base_url}{normalized_path}" if base_url else normalized_path


def normalize_teams_message_text(value: object) -> str | None:
    """把 Teams activity 的 HTML text 归一成业务链路可消费的纯文本。"""

    raw_text = _string_or_none(value)
    if raw_text is None:
        return None
    parser = _TeamsMessageHtmlTextParser()
    parser.feed(raw_text)
    parser.close()
    plain_text = parser.text()
    return _string_or_none(plain_text or unescape(raw_text))


def parse_teams_message_attachments(
    value: object,
) -> tuple[tuple[TeamsBotAttachment, ...], int]:
    """提取 Teams 文件/图片附件中可进入 source_file 的最小下载信息。

    中文注释：Teams activity 里的 attachment 既可能是用户上传文件，也可能是
    Adaptive Card、富文本图片或其它 Bot Framework 附件。这里只接受 PRD08
    允许的凭证格式，并且只抽取下载 URL、文件名和声明 MIME；真实字节、大小、
    checksum 与权限仍在后续 download/source_file 服务中校验。
    """

    if not isinstance(value, list):
        return (), 0

    accepted: list[TeamsBotAttachment] = []
    attachment_count = 0
    for raw_attachment in value:
        if not isinstance(raw_attachment, Mapping):
            continue
        attachment_count += 1
        parsed = _parse_supported_attachment(raw_attachment)
        if parsed is not None:
            accepted.append(parsed)
    return tuple(accepted), attachment_count


def _parse_supported_attachment(raw_attachment: Mapping[str, Any]) -> TeamsBotAttachment | None:
    source_content_type = _normalized_content_type(raw_attachment.get("contentType"))
    if source_content_type == TEAMS_FILE_DOWNLOAD_INFO_CONTENT_TYPE:
        return _parse_file_download_info_attachment(raw_attachment, source_content_type)
    if source_content_type in SUPPORTED_TEAMS_ATTACHMENT_MIME_TYPES:
        return _parse_inline_file_attachment(raw_attachment, source_content_type)
    return None


def _activity_locale(
    activity_payload: Mapping[str, Any],
    *,
    channel_data: Mapping[str, Any],
) -> str | None:
    """尽量从 Teams activity 里提取用户 locale。"""

    client_info = _mapping_or_empty(channel_data.get("clientInfo"))
    return (
        _string_or_none(activity_payload.get("locale"))
        or _string_or_none(channel_data.get("locale"))
        or _string_or_none(client_info.get("locale"))
    )


def _parse_file_download_info_attachment(
    raw_attachment: Mapping[str, Any],
    source_content_type: str,
) -> TeamsBotAttachment | None:
    content = _mapping_or_empty(raw_attachment.get("content"))
    download_url = _string_or_none(content.get("downloadUrl"))
    name = _string_or_none(raw_attachment.get("name"))
    declared_mime_type = _declared_mime_type_from_download_info(
        name=name,
        file_type=_string_or_none(content.get("fileType")),
    )
    if download_url is None or name is None or declared_mime_type is None:
        return None
    return TeamsBotAttachment(
        name=name,
        download_url=download_url,
        declared_mime_type=declared_mime_type,
        source_content_type=source_content_type,
    )


def _parse_inline_file_attachment(
    raw_attachment: Mapping[str, Any],
    source_content_type: str,
) -> TeamsBotAttachment | None:
    download_url = _string_or_none(raw_attachment.get("contentUrl"))
    name = _string_or_none(raw_attachment.get("name")) or _default_attachment_name(
        source_content_type
    )
    if download_url is None:
        return None
    return TeamsBotAttachment(
        name=name,
        download_url=download_url,
        declared_mime_type=_canonical_mime_type(source_content_type),
        source_content_type=source_content_type,
    )


def _declared_mime_type_from_download_info(
    *,
    name: str | None,
    file_type: str | None,
) -> str | None:
    normalized_file_type = (file_type or "").strip().casefold().lstrip(".")
    if normalized_file_type in _FILE_TYPE_TO_MIME_TYPE:
        return _FILE_TYPE_TO_MIME_TYPE[normalized_file_type]
    if name:
        suffix = name.rsplit(".", 1)[-1].strip().casefold() if "." in name else ""
        if suffix in _FILE_TYPE_TO_MIME_TYPE:
            return _FILE_TYPE_TO_MIME_TYPE[suffix]
    return None


def _default_attachment_name(content_type: str) -> str:
    suffix = {
        "image/heic": ".heic",
        "image/heif": ".heif",
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
    }.get(content_type, "")
    return f"teams-upload{suffix}"


def _canonical_mime_type(content_type: str) -> str:
    return "image/jpeg" if content_type == "image/jpg" else content_type


def _normalized_content_type(value: object) -> str:
    return (str(value) if value is not None else "").split(";", 1)[0].strip().casefold()


class _TeamsMessageHtmlTextParser(HTMLParser):
    """从 Teams message HTML 子集中提取可读文本。"""

    _BLOCK_TAGS = {"div", "p", "li", "tr", "table", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        _ = attrs
        if tag.lower() == "br":
            self._append_break()

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in self._BLOCK_TAGS:
            self._append_break()

    def handle_data(self, data: str) -> None:
        if data:
            self._parts.append(data)

    def text(self) -> str:
        return " ".join("".join(self._parts).split())

    def _append_break(self) -> None:
        if self._parts and not self._parts[-1].endswith((" ", "\n")):
            self._parts.append("\n")


def _mapping_or_empty(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _mapping_or_none(value: object) -> dict[str, object] | None:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return None


def _string_or_none(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None
