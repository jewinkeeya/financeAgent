"""审批工作流存储层的轻量类型转换工具。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime


def datetime_to_iso(value: object) -> str | None:
    """把时间值转换为 ISO UTC 字符串。
    Args:
        value: 原始时间值。
    Returns:
        str | None: 可转换时返回 ISO 字符串，否则返回可空字符串。
    """
    if isinstance(value, datetime):
        iso = value.astimezone(UTC).isoformat()
        return iso.replace("+00:00", "Z")
    return nullable_str(value)


def parse_datetime(value: object) -> datetime | None:
    """把输入值解析为 datetime。
    Args:
        value: 原始输入，支持 datetime / ISO 字符串 / None。
    Returns:
        datetime | None: 可解析时返回 datetime，否则返回 None。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            return None
        try:
            return datetime.fromisoformat(normalized.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def int_arg(value: object) -> int | None:
    """把输入值归一化为整数。
    Args:
        value: 原始输入。
    Returns:
        int | None: 无法转换时返回 None。
    """
    # Python 与 Java 常见差异：bool 是 int 的子类，所以判断顺序必须先 bool 后 int。
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return int(float(stripped))
        except ValueError:
            return None
    return None


def resolve_ticket_version(ticket_payload: Mapping[str, object]) -> int:
    """解析审批单并发版本号并保证最小为 1。

    中文说明：只接受 ticket_version，非法值或缺失统一回退 1。
    """

    parsed = int_arg(ticket_payload.get("ticket_version"))
    if parsed is None or parsed < 1:
        return 1
    return parsed


def mapping(value: object) -> dict[str, object] | None:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return None


def mapping_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    output: list[dict[str, object]] = []
    for item in value:
        if isinstance(item, Mapping):
            output.append({str(key): item_value for key, item_value in item.items()})
    return output


def nullable_str(value: object) -> str | None:
    """把输入值归一化为可空字符串。
    Args:
        value: 原始输入。
    Returns:
        str | None: 空白字符串会被折叠为 None。
    """
    if value is None:
        return None
    if isinstance(value, str):
        normalized = value.strip()
        return normalized or None
    return str(value)


def string_list(value: object) -> list[str]:
    """把输入值归一化为字符串列表。
    Args:
        value: 原始输入，支持 str / Sequence / None。
    Returns:
        list[str]: 去空项后的字符串列表。
    """
    # Python 与 Java 常见差异：str 也实现了 Sequence。
    # 先处理 str，避免把单个字符串误拆成字符列表。
    if value is None:
        return []
    if isinstance(value, str):
        normalized = value.strip()
        return [normalized] if normalized else []
    if isinstance(value, Sequence):
        output: list[str] = []
        for item in value:
            if isinstance(item, str):
                normalized = item.strip()
                if normalized:
                    output.append(normalized)
            elif item is not None:
                output.append(str(item))
        return output
    return []


def now_iso() -> str:
    """返回当前 UTC 时间的 ISO 字符串。"""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
