"""审批草稿 material comparison helper。"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal


def stable_ticket_material(value: object, *, key: str) -> str:
    """把审批草稿关键字段转成稳定比较串。"""

    if key == "expected_date":
        text = _nullable_str(value)
        return text[:10] if text is not None else ""
    return material_json(value)


def material_json(value: object) -> str:
    """生成排序稳定的 JSON 字符串，供 workflow context diff 使用。"""

    return json.dumps(value, default=_material_json_default, ensure_ascii=False, sort_keys=True)


def int_value(value: object) -> int | None:
    """把常见 JSON 数值形态收敛为 int。"""

    if value is None or isinstance(value, bool):
        return None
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


def positive_int_value(value: object) -> int | None:
    """只接受正整数，供金额 minor unit 与版本等字段复用。"""

    int_value_result = int_value(value)
    return int_value_result if int_value_result is not None and int_value_result > 0 else None


def mapping_list(value: object) -> list[dict[str, object]]:
    """把 JSON list[object] 安全裁剪成 list[dict[str, object]]。"""

    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    return [
        {str(key): item_value for key, item_value in item.items()}
        for item in value
        if isinstance(item, Mapping)
    ]


def mapping(value: object) -> dict[str, object] | None:
    """把 Mapping 安全复制成普通 dict。"""

    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return None


def dedupe(values: Sequence[str]) -> list[str]:
    """按首次出现顺序去重字符串列表。"""

    output: list[str] = []
    for value in values:
        text = value.strip()
        if not text or text in output:
            continue
        output.append(text)
    return output


def now_iso() -> str:
    """返回审批草稿快照使用的 UTC ISO 字符串。"""

    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _material_json_default(value: object) -> object:
    if isinstance(value, Decimal):
        return float(value)
    return str(value)


def _nullable_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
