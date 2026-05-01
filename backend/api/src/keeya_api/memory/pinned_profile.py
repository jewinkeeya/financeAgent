"""企业级 pinned profile 衍生层。

本模块把 PRD10 中的 `L0 pinned` 能力压缩成 deterministic 的文件化实现：
1. 只从当前 company 的 active topic manifest 提炼稳定画像，不读取业务数据库；
2. 只聚合 `feedback / user / project` 这类对后续对话最有帮助的稳定约束；
3. 产物写到 `company_root/pinned/stable-profile.md`，供主聊天 prompt 直接注入。
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from keeya_api.memory.files import read_working_set_payload, write_working_set_payload
from keeya_api.memory.scope import MemoryScope
from keeya_api.memory.topics import TopicManifestEntry, scan_topic_manifests

_PINNED_TOPIC_TYPES: Final[tuple[str, ...]] = ("feedback", "user", "project")
_MAX_ENTRIES_PER_SECTION: Final[int] = 4


def rebuild_pinned_profile(scope: MemoryScope) -> int:
    """重建企业级 pinned profile，并返回当前保留的条目数。"""

    grouped_entries: dict[str, list[dict[str, object]]] = {
        topic_type: [] for topic_type in _PINNED_TOPIC_TYPES
    }
    for manifest in scan_topic_manifests(scope):
        if manifest.status != "active":
            continue
        if manifest.company_id not in {None, scope.company_id}:
            continue
        if manifest.topic_type not in grouped_entries:
            continue
        grouped_entries[manifest.topic_type].append(_build_pinned_entry(manifest))

    trimmed_entries: dict[str, list[dict[str, object]]] = {}
    latest_updated_at = "1970-01-01T00:00:00Z"
    total_entries = 0
    summary_lines: list[str] = []
    for topic_type in _PINNED_TOPIC_TYPES:
        entries = sorted(
            grouped_entries[topic_type],
            key=lambda item: (
                _updated_at_sort_key(item.get("updated_at")),
                str(item.get("slug") or ""),
            ),
            reverse=True,
        )[:_MAX_ENTRIES_PER_SECTION]
        trimmed_entries[topic_type] = entries
        total_entries += len(entries)
        for entry in entries:
            latest_updated_at = max(
                latest_updated_at,
                str(entry.get("updated_at") or "1970-01-01T00:00:00Z"),
            )
            description = str(entry.get("description") or "").strip()
            if description:
                summary_lines.append(f"{topic_type}: {description}")

    write_working_set_payload(
        _pinned_profile_path(scope),
        title="Stable Profile",
        payload={
            "updated_at": latest_updated_at,
            "feedback": trimmed_entries["feedback"],
            "user": trimmed_entries["user"],
            "project": trimmed_entries["project"],
            "summary_lines": summary_lines,
        },
    )
    return total_entries


def read_pinned_profile(scope: MemoryScope) -> dict[str, object]:
    """读取当前企业的 pinned profile；若不存在则返回空画像。"""

    pinned_profile_path = _pinned_profile_path(scope)
    if not pinned_profile_path.exists():
        return _empty_pinned_profile()
    try:
        payload = read_working_set_payload(pinned_profile_path)
    except Exception:
        return _empty_pinned_profile()
    if not isinstance(payload, dict):
        return _empty_pinned_profile()
    return {
        "updated_at": str(payload.get("updated_at") or "1970-01-01T00:00:00Z"),
        "feedback": _entry_list(payload.get("feedback")),
        "user": _entry_list(payload.get("user")),
        "project": _entry_list(payload.get("project")),
        "summary_lines": [str(item) for item in payload.get("summary_lines", []) if str(item)],
    }


def _build_pinned_entry(manifest: TopicManifestEntry) -> dict[str, object]:
    return {
        "slug": manifest.slug,
        "topic_type": manifest.topic_type,
        "description": manifest.description,
        "relative_path": manifest.relative_path,
        "updated_at": manifest.updated_at,
    }


def _pinned_profile_path(scope: MemoryScope) -> Path:
    return scope.company_root / "pinned" / "stable-profile.md"


def _empty_pinned_profile() -> dict[str, object]:
    return {
        "updated_at": "1970-01-01T00:00:00Z",
        "feedback": [],
        "user": [],
        "project": [],
        "summary_lines": [],
    }


def _entry_list(raw_value: object) -> list[dict[str, object]]:
    if not isinstance(raw_value, list):
        return []
    sanitized_entries: list[dict[str, object]] = []
    for item in raw_value:
        if not isinstance(item, dict):
            continue
        sanitized_entries.append(
            {
                "slug": str(item.get("slug") or ""),
                "topic_type": str(item.get("topic_type") or ""),
                "description": str(item.get("description") or ""),
                "relative_path": str(item.get("relative_path") or ""),
                "updated_at": item.get("updated_at"),
            }
        )
    return sanitized_entries


def _updated_at_sort_key(raw_value: object) -> datetime:
    if not isinstance(raw_value, str) or not raw_value.strip():
        return datetime.fromtimestamp(0, tz=UTC)
    try:
        return datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.fromtimestamp(0, tz=UTC)
