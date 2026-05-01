"""聊天历史归档辅助函数。

这里的函数只负责平台归一、消息 payload 规范化和预览文本提取，
不承担数据库事务或业务权限判断，便于在 Main Chat 与 Teams Bot 两条链路复用。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from uuid import uuid4

from keeya_api.application.prompt_dispatch_intake import normalize_message_content

from .constants import (
    CHAT_CLIENT_PLATFORM_DESKTOP,
    CHAT_CLIENT_PLATFORM_TEAM_BOT,
    CHAT_CLIENT_PLATFORM_WEB,
    CHAT_CLIENT_PLATFORMS,
)

RESTORABLE_ATTACHMENT_SOURCE_TYPE = "data"
_ATTACHMENT_PART_TYPES = {"audio", "document", "image", "video"}
CHAT_HISTORY_JSON_INLINE_BYTE_LIMIT = 256 * 1024
_COMPACTED_HISTORY_REASON = "chat_history_json_size_limit"


def normalize_client_platform(raw_client_platform: str | None) -> str:
    """把入口端标记规整到受支持的平台值集合内。"""

    normalized = (raw_client_platform or "").strip().lower()
    if normalized in CHAT_CLIENT_PLATFORMS:
        return normalized
    return CHAT_CLIENT_PLATFORM_DESKTOP


def is_supported_desktop_client_platform(client_platform: str) -> bool:
    """桌面权限语义下只允许 `web` / `desktop` 两种前端入口。"""

    return client_platform in {CHAT_CLIENT_PLATFORM_WEB, CHAT_CLIENT_PLATFORM_DESKTOP}


def build_chat_session_id() -> str:
    """生成聊天会话主键。"""

    return f"chat_session_{uuid4().hex[:16]}"


def build_chat_message_id() -> str:
    """生成聊天消息主键。"""

    return f"chat_message_{uuid4().hex[:16]}"


def coerce_enum_like(value: object) -> str:
    """把 Enum 或普通字符串统一转成业务保存用的纯文本值。"""

    raw_value = getattr(value, "value", value)
    if isinstance(raw_value, str):
        return raw_value
    return str(raw_value)


def build_message_payload(
    *,
    archived_message_id: str,
    role: str,
    content: object,
    metadata: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """把归档消息规范成前端可直接恢复到 CopilotKit 的最小消息形状。

    中文注释：这里显式只保存聊天渲染真正需要的字段：
    1. `id/role/content/metadata` 足以恢复 CopilotKit 消息列表；
    2. 不把临时 run 对象、HTTP 头或鉴权对象塞进 payload_json；
    3. 通过归档侧生成的新消息 ID 保证历史回放时消息主键稳定且全局唯一。
    """

    payload: dict[str, object] = {
        "id": archived_message_id,
        "role": role,
        "content": content,
    }
    if metadata:
        payload["metadata"] = dict(metadata)
    return payload


def sanitize_restorable_message_content(content: object) -> object:
    """移除历史回放不需要的附件二进制内容，只保留可展示和可追溯的引用字段。"""

    if not isinstance(content, Sequence) or isinstance(content, (str, bytes, bytearray)):
        return content
    return [_sanitize_restorable_content_part(part) for part in content]


def sanitize_chat_history_storage_values(
    *,
    content: object,
    metadata: Mapping[str, object] | None,
    payload: Mapping[str, object],
    byte_limit: int = CHAT_HISTORY_JSON_INLINE_BYTE_LIMIT,
) -> tuple[object, dict[str, object] | None, dict[str, object]]:
    """生成可以安全写入 `chat_messages` 的轻量 JSON 快照。

    AI 编辑注释：这是聊天历史的最后一道入库保护。上游 Main Chat、Teams Bot 或未来
    新入口即使忘记清理附件，走到这里也会先删除 source.value；若清理后仍超过阈值，
    只保留文本预览和审批等业务引用，避免再次把大块 OCR/debug payload 写入 JSONB。
    该函数只处理聊天归档副本，不触碰 source_files、OCR、审批单等正式业务真相源。
    """

    normalized_limit = max(1, byte_limit)
    sanitized_content = sanitize_restorable_message_content(content)
    sanitized_metadata = _sanitize_chat_history_metadata(metadata, byte_limit=normalized_limit)
    sanitized_payload = dict(payload)
    if "content" in sanitized_payload:
        sanitized_payload["content"] = sanitize_restorable_message_content(
            sanitized_payload.get("content")
        )
    if "metadata" in sanitized_payload:
        payload_metadata = _sanitize_chat_history_metadata(
            sanitized_payload.get("metadata"),
            byte_limit=normalized_limit,
        )
        if payload_metadata is None:
            sanitized_payload.pop("metadata", None)
        else:
            sanitized_payload["metadata"] = payload_metadata
    elif sanitized_metadata is not None:
        sanitized_payload["metadata"] = sanitized_metadata

    if _json_size_bytes(sanitized_content) > normalized_limit:
        sanitized_content = _compact_large_content(sanitized_content)
    if sanitized_metadata is not None and _json_size_bytes(sanitized_metadata) > normalized_limit:
        sanitized_metadata = _compact_metadata_for_archive(
            sanitized_metadata,
            byte_limit=normalized_limit,
        )
    if _json_size_bytes(sanitized_payload) > normalized_limit:
        sanitized_payload = _compact_payload_for_archive(
            sanitized_payload,
            fallback_content=sanitized_content,
            byte_limit=normalized_limit,
        )
    return sanitized_content, sanitized_metadata, sanitized_payload


def _sanitize_restorable_content_part(part: object) -> object:
    if not isinstance(part, Mapping):
        return part
    part_type = part.get("type")
    source = part.get("source")
    if part_type not in _ATTACHMENT_PART_TYPES or not isinstance(source, Mapping):
        return dict(part)

    metadata = ensure_json_mapping(part.get("metadata")) or {}
    sanitized_source: dict[str, object] = {
        "type": RESTORABLE_ATTACHMENT_SOURCE_TYPE,
        "value": "",
    }
    mime_type = source.get("mimeType") or source.get("mime_type") or metadata.get("mime_type")
    if isinstance(mime_type, str) and mime_type.strip():
        sanitized_source["mimeType"] = mime_type.strip()

    # AI 编辑注释：Main Chat 运行时已经在上传阶段把文件落到 source_files，
    # 历史回放只需要文件名、mime type、source_file_id 等引用信息。这里刻意清空
    # CopilotKit 附件 source.value，避免把同一份文件以 base64 形式重复写入聊天历史。
    # source.type 仍必须保持 AG-UI 合法的 `data`，否则下一次 /run 会把历史消息回显到
    # RUN_STARTED.input.messages，浏览器端事件校验会在第一个事件失败，导致 assistant 回复不渲染。
    sanitized_part = dict(part)
    sanitized_part["source"] = sanitized_source
    if metadata:
        sanitized_part["metadata"] = metadata
    return sanitized_part


def _sanitize_chat_history_metadata(
    metadata: object,
    *,
    byte_limit: int,
) -> dict[str, object] | None:
    normalized_metadata = ensure_json_mapping(metadata)
    if normalized_metadata is None:
        return None
    if _json_size_bytes(normalized_metadata) <= byte_limit:
        return normalized_metadata
    compacted_metadata = _compact_metadata_for_archive(
        normalized_metadata,
        byte_limit=byte_limit,
    )
    compacted_metadata["history_archive"] = _history_archive_compaction_marker(byte_limit)
    return compacted_metadata


def _compact_payload_for_archive(
    payload: Mapping[str, object],
    *,
    fallback_content: object,
    byte_limit: int,
) -> dict[str, object]:
    compacted_payload: dict[str, object] = {}
    message_id = _read_non_empty_text(payload.get("id"))
    if message_id is not None:
        compacted_payload["id"] = message_id

    role = _read_non_empty_text(payload.get("role"))
    if role is not None:
        compacted_payload["role"] = role

    compacted_content = payload.get("content", fallback_content)
    if _json_size_bytes(compacted_content) > byte_limit:
        compacted_content = _compact_large_content(compacted_content)
    compacted_payload["content"] = compacted_content

    metadata = _compact_metadata_for_archive(
        ensure_json_mapping(payload.get("metadata")) or {},
        byte_limit=byte_limit,
    )
    metadata["history_archive"] = _history_archive_compaction_marker(byte_limit)
    compacted_payload["metadata"] = metadata
    if _json_size_bytes(compacted_payload) <= byte_limit:
        return compacted_payload

    # AI 编辑注释：极端情况下业务 metadata 本身仍可能过大。第二层兜底只保留
    # 文本预览和 history_archive 标记，宁可丢弃聊天快照调试细节，也不让历史表
    # 再次膨胀到拖慢 Main Chat 首屏或 DBeaver `SELECT *`。
    fallback_payload: dict[str, object] = {
        "content": extract_text_preview(compacted_content),
        "metadata": {"history_archive": _history_archive_compaction_marker(byte_limit)},
    }
    if message_id is not None:
        fallback_payload["id"] = message_id
    if role is not None:
        fallback_payload["role"] = role
    return fallback_payload


def _compact_large_content(content: object) -> object:
    preview = extract_text_preview(content)
    if preview:
        return preview
    if isinstance(content, str):
        return content[:2000]
    return ""


def _compact_metadata_for_archive(
    metadata: Mapping[str, object],
    *,
    byte_limit: int,
) -> dict[str, object]:
    compacted: dict[str, object] = {}
    for key, value in metadata.items():
        if key == "keeya_run_result":
            run_result = _compact_keeya_run_result(value)
            if run_result:
                compacted[key] = run_result
            continue
        if key == "approval_card_ref":
            approval_ref = _compact_approval_ref(value)
            if approval_ref:
                compacted[key] = approval_ref
            continue
        if _is_small_scalar_json_value(value, byte_limit=4096):
            compacted[str(key)] = value
    return compacted


def _compact_keeya_run_result(value: object) -> dict[str, object]:
    run_result = ensure_json_mapping(value)
    if run_result is None:
        return {}

    compacted: dict[str, object] = {}
    for key in (
        "status",
        "task_state",
        "reply_kind",
        "business_trustworthy",
        "business_ref_type",
        "business_ref_id",
        "primary_reason_code",
        "error_code",
        "provider_error_code",
    ):
        if key in run_result and _is_small_scalar_json_value(run_result[key], byte_limit=4096):
            compacted[key] = run_result[key]

    approval_ref = _compact_approval_ref(run_result.get("approval_card_ref"))
    if not approval_ref:
        approval_ref = _approval_ref_from_submit_card(run_result.get("approval_submit_card"))
    if approval_ref:
        compacted["approval_card_ref"] = approval_ref
        compacted.setdefault("business_ref_type", "approval_ticket")
        compacted.setdefault("business_ref_id", approval_ref["business_ref_id"])
    return compacted


def _approval_ref_from_submit_card(value: object) -> dict[str, object]:
    submit_card = ensure_json_mapping(value)
    if submit_card is None:
        return {}
    ticket_id = _read_first_text(
        submit_card,
        "approval_ticket_id",
        "approvalTicketId",
        "ticket_id",
        "ticketId",
    )
    if ticket_id is None:
        return {}
    approval_ref: dict[str, object] = {
        "business_ref_id": ticket_id,
        "business_ref_type": "approval_ticket",
        "card_type": "approval_submit_card",
        "ticket_id": ticket_id,
    }
    ticket_type = _read_first_text(submit_card, "ticket_type", "ticketType")
    if ticket_type is not None:
        approval_ref["ticket_type"] = ticket_type
    ticket_version = submit_card.get("ticket_version", submit_card.get("ticketVersion"))
    if isinstance(ticket_version, int) and not isinstance(ticket_version, bool):
        approval_ref["ticket_version"] = ticket_version
    return approval_ref


def _compact_approval_ref(value: object) -> dict[str, object]:
    raw_ref = ensure_json_mapping(value)
    if raw_ref is None:
        return {}
    ticket_id = _read_first_text(
        raw_ref,
        "business_ref_id",
        "ref_id",
        "ticket_id",
        "ticketId",
    )
    if ticket_id is None:
        return {}
    compacted_ref: dict[str, object] = {
        "business_ref_id": ticket_id,
        "business_ref_type": "approval_ticket",
        "card_type": _read_first_text(raw_ref, "card_type", "cardType")
        or "approval_submit_card",
        "ticket_id": ticket_id,
    }
    ticket_type = _read_first_text(raw_ref, "ticket_type", "ticketType")
    if ticket_type is not None:
        compacted_ref["ticket_type"] = ticket_type
    ticket_version = raw_ref.get("ticket_version", raw_ref.get("ticketVersion"))
    if isinstance(ticket_version, int) and not isinstance(ticket_version, bool):
        compacted_ref["ticket_version"] = ticket_version
    return compacted_ref


def _history_archive_compaction_marker(byte_limit: int) -> dict[str, object]:
    return {
        "byte_limit": byte_limit,
        "compacted": True,
        "reason": _COMPACTED_HISTORY_REASON,
    }


def _is_small_scalar_json_value(value: object, *, byte_limit: int) -> bool:
    if value is None or isinstance(value, (bool, int, float)):
        return True
    if isinstance(value, str):
        return _json_size_bytes(value) <= byte_limit
    return False


def _read_first_text(mapping: Mapping[str, object], *keys: str) -> str | None:
    for key in keys:
        text = _read_non_empty_text(mapping.get(key))
        if text is not None:
            return text
    return None


def _read_non_empty_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _json_size_bytes(value: object) -> int:
    return len(
        json.dumps(
            value,
            default=str,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )


def extract_text_preview(content: object, *, max_length: int = 2000) -> str:
    """从字符串或 AG-UI content parts 里提取可索引的预览文本。"""

    normalized_content = normalize_message_content(content)
    if not normalized_content:
        return ""
    return normalized_content[:max_length]


def extract_latest_user_message_payload(
    request_payload: Mapping[str, object],
) -> Mapping[str, object] | None:
    """从 CopilotKit 请求体里提取当前 run 最后一条用户消息原文。"""

    messages = request_payload.get("messages")
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes, bytearray)):
        return None
    for message in reversed(messages):
        if isinstance(message, Mapping) and message.get("role") == "user":
            return message
    return None


def ensure_json_mapping(value: object) -> dict[str, object] | None:
    """把 JSON-like mapping 安全转成普通 dict。"""

    if not isinstance(value, Mapping):
        return None
    return {str(key): nested_value for key, nested_value in value.items()}


def default_team_bot_client_platform() -> str:
    """返回 Teams Bot 固定使用的平台标记。"""

    return CHAT_CLIENT_PLATFORM_TEAM_BOT
