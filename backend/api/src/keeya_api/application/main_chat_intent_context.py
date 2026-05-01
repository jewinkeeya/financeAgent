"""Main Chat 意图路由使用的轻量上下文 hint。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence


def count_previous_ocr_context(request_payload: Mapping[str, object]) -> int:
    """从最近 assistant 消息估算 OCR 上下文数量，不读取业务库。"""

    messages = request_payload.get("messages")
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes, bytearray)):
        return 0
    count = 0
    for message in list(messages[:-1]):
        if not isinstance(message, Mapping) or message.get("role") != "assistant":
            continue
        lowered = _stringify_context_value(message.get("content")).lower()
        if any(keyword in lowered for keyword in ("ocr", "evidence", "凭证识别", "识别结果")):
            count += 1
    return count


def has_previous_approval_draft_context(request_payload: Mapping[str, object]) -> bool:
    """检测前文是否已有审批草稿卡，用于避免把确认类话术建成新草稿。"""

    messages = request_payload.get("messages")
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes, bytearray)):
        return False
    for message in list(messages[:-1]):
        if not isinstance(message, Mapping) or message.get("role") != "assistant":
            continue
        lowered = _stringify_context_value(message.get("content")).lower()
        if any(
            keyword in lowered for keyword in ("approval draft", "approval_preparation", "审批单")
        ):
            return True
    return False


def current_page_hint(request_payload: Mapping[str, object]) -> str | None:
    """读取结构化页面 hint；自由聊天文本本身不能伪造当前页面。"""

    for key in ("state", "forwardedProps", "context"):
        hint = _find_context_string(
            request_payload.get(key),
            {"current_page", "page", "context_id"},
        )
        if hint is not None:
            return hint
    return None


def _find_context_string(value: object, keys: set[str]) -> str | None:
    if isinstance(value, Mapping):
        for key, raw_value in value.items():
            if str(key) in keys and isinstance(raw_value, str) and raw_value.strip():
                return raw_value.strip()
            nested = _find_context_string(raw_value, keys)
            if nested is not None:
                return nested
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for item in value:
            nested = _find_context_string(item, keys)
            if nested is not None:
                return nested
    return None


def _stringify_context_value(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return " ".join(_stringify_context_value(item) for item in value.values())
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return " ".join(_stringify_context_value(item) for item in value)
    return ""
