"""generic memory topic 管理服务。

本模块为 `reference / feedback / project / user` 提供正式写入入口，
并为 `vendors / invoices / banks` 这类 writeback-managed topic 提供只读管理与
生命周期操作。这样可以把 topic 管理闭环从 `rules` 扩展到其它中期记忆类型，
同时仍维持 OCR/checker 受控写回边界。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from keeya_api.memory.files import ensure_memory_workspace
from keeya_api.memory.pinned_profile import rebuild_pinned_profile
from keeya_api.memory.scope import MemoryScope
from keeya_api.memory.topics import parse_topic_file, scan_topic_manifests
from keeya_api.utils.text import normalize_text

_SECTION_HEADER_RE = re.compile(r"^##\s+", re.MULTILINE)
_FRONTMATTER_DELIMITER = "---\n"
_FRONTMATTER_STATUS_RE = re.compile(r"^(status:\s*)([^\n]+)$", re.MULTILINE)
_SLUG_SANITIZE_RE = re.compile(r"[^a-z0-9]+")
_STANDARD_METADATA_KEYS = frozenset(
    {
        "name",
        "description",
        "type",
        "company_id",
        "status",
        "source",
        "source_channel",
        "actor_id",
        "created_at",
        "updated_at",
        "tags",
    }
)
_MANUAL_MUTABLE_TOPIC_DIRECTORIES = {
    "reference": "reference",
    "feedback": "feedback",
    "project": "project",
    "user": "user",
}
_LIFECYCLE_MUTABLE_TOPIC_DIRECTORIES = frozenset(
    {
        "reference",
        "feedback",
        "project",
        "user",
        "vendors",
        "invoices",
        "banks",
    }
)
_LISTABLE_TOPIC_DIRECTORIES = frozenset(
    [*_MANUAL_MUTABLE_TOPIC_DIRECTORIES.values(), "vendors", "invoices", "banks"]
)
_PINNED_TOPIC_TYPES = frozenset({"feedback", "project", "user"})


@dataclass(frozen=True, slots=True)
class GenericTopicRecord:
    """通用 memory topic 的标准化视图。"""

    slug: str
    path: Path
    relative_path: str
    directory_name: str
    name: str
    description: str
    topic_type: str
    company_id: str
    status: str
    source: str
    source_channel: str
    actor_id: str | None
    created_at: str
    updated_at: str
    tags: tuple[str, ...]
    metadata: dict[str, str | list[str]]
    body: str


@dataclass(frozen=True, slots=True)
class GenericTopicListItem:
    slug: str
    relative_path: str
    directory_name: str
    name: str
    description: str
    topic_type: str
    company_id: str
    status: str
    updated_at: str
    tags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GenericTopicMutationResult:
    created: bool
    updated: bool
    topic: GenericTopicRecord


@dataclass(frozen=True, slots=True)
class GenericTopicStatusMutationResult:
    changed: bool
    topic: GenericTopicRecord


def list_generic_topics(
    scope: MemoryScope,
    *,
    topic_type: str | None = None,
    status: str | None = None,
) -> list[GenericTopicListItem]:
    """列出非 rule 的通用 topic，供管理面使用。"""

    normalized_topic_type = _normalize_optional_topic_type(topic_type)
    normalized_status = _normalize_optional_status(status)
    items: list[GenericTopicListItem] = []
    for manifest in scan_topic_manifests(scope):
        directory_name = manifest.path.parent.name
        if directory_name not in _LISTABLE_TOPIC_DIRECTORIES:
            continue
        if normalized_topic_type is not None and manifest.topic_type != normalized_topic_type:
            continue
        if normalized_status is not None and manifest.status != normalized_status:
            continue
        items.append(
            GenericTopicListItem(
                slug=manifest.slug,
                relative_path=manifest.relative_path,
                directory_name=directory_name,
                name=manifest.name,
                description=manifest.description,
                topic_type=manifest.topic_type,
                company_id=manifest.company_id or scope.company_id,
                status=manifest.status,
                updated_at=manifest.updated_at or "1970-01-01T00:00:00Z",
                tags=manifest.tags,
            )
        )
    return sorted(items, key=lambda item: (item.updated_at, item.slug), reverse=True)


def get_generic_topic(
    scope: MemoryScope,
    *,
    directory_name: str,
    slug: str,
) -> GenericTopicRecord:
    """读取单个 generic topic。"""

    normalized_directory = _normalize_directory_name(directory_name)
    if normalized_directory not in _LISTABLE_TOPIC_DIRECTORIES:
        raise ValueError("unsupported topic directory")
    path = scope.topics_root / normalized_directory / f"{slug}.md"
    if not path.is_file():
        raise FileNotFoundError(slug)
    return parse_generic_topic_file(path, expected_company_id=scope.company_id)


def create_generic_topic(
    scope: MemoryScope,
    *,
    topic_type: str,
    name: str,
    description: str,
    body: str,
    tags: list[str],
    metadata: dict[str, object] | None,
    actor_id: str,
    source_channel: str,
    source: str = "manual_library",
    slug: str | None = None,
) -> GenericTopicMutationResult:
    """创建或更新允许人工维护的 generic topic。"""

    ensure_memory_workspace(scope)
    normalized_topic_type = _normalize_mutable_topic_type(topic_type)
    directory_name = _MANUAL_MUTABLE_TOPIC_DIRECTORIES[normalized_topic_type]
    topic_slug = _resolved_slug(slug=slug, name=name, description=description)
    path = scope.topics_root / directory_name / f"{topic_slug}.md"
    existing = (
        parse_generic_topic_file(path, expected_company_id=scope.company_id)
        if path.exists()
        else None
    )
    topic = _persist_generic_topic(
        scope=scope,
        path=path,
        directory_name=directory_name,
        topic_type=normalized_topic_type,
        name=name,
        description=description,
        body=body,
        tags=tags,
        metadata=metadata or {},
        actor_id=actor_id,
        source_channel=source_channel,
        source=source,
        created_at=existing.created_at if existing is not None else None,
    )
    return GenericTopicMutationResult(
        created=existing is None,
        updated=existing is not None,
        topic=topic,
    )


def update_generic_topic(
    scope: MemoryScope,
    *,
    directory_name: str,
    slug: str,
    topic_type: str,
    name: str,
    description: str,
    body: str,
    tags: list[str],
    metadata: dict[str, object] | None,
    actor_id: str,
    source_channel: str,
    source: str = "manual_library",
) -> GenericTopicMutationResult:
    """更新已有 generic topic；仅允许人工可维护类型。"""

    current = get_generic_topic(scope, directory_name=directory_name, slug=slug)
    normalized_topic_type = _normalize_mutable_topic_type(topic_type)
    if current.topic_type != normalized_topic_type:
        raise ValueError("topic_type does not match existing topic")
    if current.directory_name != _MANUAL_MUTABLE_TOPIC_DIRECTORIES[normalized_topic_type]:
        raise ValueError("manual mutation is not allowed for this topic type")
    updated = _persist_generic_topic(
        scope=scope,
        path=current.path,
        directory_name=current.directory_name,
        topic_type=current.topic_type,
        name=name,
        description=description,
        body=body,
        tags=tags,
        metadata=metadata or {},
        actor_id=actor_id,
        source_channel=source_channel,
        source=source,
        created_at=current.created_at,
    )
    return GenericTopicMutationResult(created=False, updated=True, topic=updated)


def archive_generic_topic(
    scope: MemoryScope,
    *,
    directory_name: str,
    slug: str,
) -> GenericTopicStatusMutationResult:
    return set_generic_topic_status(
        scope,
        directory_name=directory_name,
        slug=slug,
        next_status="archived",
    )


def reactivate_generic_topic(
    scope: MemoryScope,
    *,
    directory_name: str,
    slug: str,
) -> GenericTopicStatusMutationResult:
    return set_generic_topic_status(
        scope,
        directory_name=directory_name,
        slug=slug,
        next_status="active",
    )


def set_generic_topic_status(
    scope: MemoryScope,
    *,
    directory_name: str,
    slug: str,
    next_status: str,
) -> GenericTopicStatusMutationResult:
    """切换 generic topic 的生命周期状态。"""

    normalized_directory = _normalize_directory_name(directory_name)
    if normalized_directory not in _LIFECYCLE_MUTABLE_TOPIC_DIRECTORIES:
        raise ValueError("topic lifecycle mutation is not allowed for this directory")
    normalized_status = _normalize_status(next_status)
    current = get_generic_topic(scope, directory_name=normalized_directory, slug=slug)
    if current.status == normalized_status:
        _refresh_memory_section(scope, directory_name=normalized_directory)
        _maybe_rebuild_pinned_profile(scope, topic_type=current.topic_type)
        return GenericTopicStatusMutationResult(changed=False, topic=current)
    contents = current.path.read_text(encoding="utf-8")
    updated_contents = _replace_frontmatter_status(contents, next_status=normalized_status)
    current.path.write_text(updated_contents, encoding="utf-8")
    _refresh_memory_section(scope, directory_name=normalized_directory)
    _maybe_rebuild_pinned_profile(scope, topic_type=current.topic_type)
    return GenericTopicStatusMutationResult(
        changed=True,
        topic=parse_generic_topic_file(current.path, expected_company_id=scope.company_id),
    )


def parse_generic_topic_file(path: Path, *, expected_company_id: str) -> GenericTopicRecord:
    """解析 generic topic 文件。"""

    metadata, body = parse_topic_file(path)
    company_id = _metadata_str(metadata, "company_id")
    if company_id not in {None, expected_company_id}:
        raise ValueError("topic company_id does not match scope")
    topic_type = _metadata_str(metadata, "type")
    description = _metadata_str(metadata, "description")
    if not topic_type or not description:
        raise ValueError("generic topic file is missing required metadata")
    directory_name = path.parent.name
    sanitized_metadata = {
        key: value
        for key, value in metadata.items()
        if key not in _STANDARD_METADATA_KEYS
    }
    return GenericTopicRecord(
        slug=path.stem,
        path=path,
        relative_path=str(path.relative_to(path.parents[2])),
        directory_name=directory_name,
        name=_metadata_str(metadata, "name") or path.stem,
        description=description,
        topic_type=topic_type,
        company_id=company_id or expected_company_id,
        status=_metadata_str(metadata, "status") or "active",
        source=_metadata_str(metadata, "source") or "unknown",
        source_channel=_metadata_str(metadata, "source_channel") or "unknown",
        actor_id=_metadata_str(metadata, "actor_id"),
        created_at=_metadata_str(metadata, "created_at") or "1970-01-01T00:00:00Z",
        updated_at=_metadata_str(metadata, "updated_at") or "1970-01-01T00:00:00Z",
        tags=tuple(_metadata_list(metadata, "tags")),
        metadata=sanitized_metadata,
        body=body,
    )


def _persist_generic_topic(
    *,
    scope: MemoryScope,
    path: Path,
    directory_name: str,
    topic_type: str,
    name: str,
    description: str,
    body: str,
    tags: list[str],
    metadata: dict[str, object],
    actor_id: str,
    source_channel: str,
    source: str,
    created_at: str | None,
) -> GenericTopicRecord:
    normalized_name = name.strip()
    normalized_description = description.strip()
    normalized_body = body.strip()
    if not normalized_name:
        raise ValueError("name is required")
    if not normalized_description:
        raise ValueError("description is required")
    if not normalized_body:
        raise ValueError("body is required")
    normalized_metadata = _normalize_mutation_metadata(metadata)
    normalized_tags = sorted({tag.strip() for tag in tags if tag.strip()})
    now = _utc_now_isoformat()
    document = _render_topic_document(
        metadata_items=[
            ("name", normalized_name),
            ("description", normalized_description),
            ("type", topic_type),
            ("company_id", scope.company_id),
            ("status", "active"),
            ("source", source),
            ("source_channel", source_channel),
            ("actor_id", actor_id),
            ("created_at", created_at or now),
            ("updated_at", now),
            ("tags", normalized_tags),
            *sorted(normalized_metadata.items()),
        ],
        body=normalized_body,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document, encoding="utf-8")
    _refresh_memory_section(scope, directory_name=directory_name)
    _maybe_rebuild_pinned_profile(scope, topic_type=topic_type)
    return parse_generic_topic_file(path, expected_company_id=scope.company_id)


def _normalize_mutation_metadata(raw_metadata: dict[str, object]) -> dict[str, str | list[str]]:
    normalized: dict[str, str | list[str]] = {}
    for key, value in raw_metadata.items():
        normalized_key = str(key).strip()
        if not normalized_key:
            continue
        if normalized_key in _STANDARD_METADATA_KEYS:
            raise ValueError(f"reserved metadata key is not allowed: {normalized_key}")
        if isinstance(value, list):
            normalized[normalized_key] = [str(item).strip() for item in value if str(item).strip()]
            continue
        normalized[normalized_key] = str(value).strip()
    return normalized


def _refresh_memory_section(scope: MemoryScope, *, directory_name: str) -> None:
    memory_index_path = scope.company_root / "MEMORY.md"
    section_title = f"## {directory_name}"
    section_lines = _build_section_lines(scope, directory_name=directory_name) or ["- pending"]
    updated_contents = _replace_memory_section(
        memory_index_path.read_text(encoding="utf-8"),
        title=section_title,
        section_lines=section_lines,
    )
    memory_index_path.write_text(updated_contents, encoding="utf-8")


def _build_section_lines(scope: MemoryScope, *, directory_name: str) -> list[str]:
    lines: list[str] = []
    for path in sorted((scope.topics_root / directory_name).glob("*.md")):
        metadata, _body = parse_topic_file(path)
        if (_metadata_str(metadata, "status") or "active") != "active":
            continue
        description = _metadata_str(metadata, "description") or path.stem
        lines.append(f"- {path.relative_to(scope.company_root)}: {description}")
    return lines


def _replace_memory_section(contents: str, *, title: str, section_lines: list[str]) -> str:
    lines = contents.splitlines()
    try:
        start_index = lines.index(title)
    except ValueError:
        rebuilt = contents.rstrip("\n")
        return "\n".join([rebuilt, "", title, *section_lines, ""]).lstrip("\n")
    end_index = len(lines)
    for index in range(start_index + 1, len(lines)):
        if _SECTION_HEADER_RE.match(lines[index]):
            end_index = index
            break
    new_lines = lines[:start_index] + [title, *section_lines, ""] + lines[end_index:]
    return "\n".join(new_lines).rstrip() + "\n"


def _replace_frontmatter_status(contents: str, *, next_status: str) -> str:
    if not contents.startswith(_FRONTMATTER_DELIMITER):
        raise ValueError("topic file is missing frontmatter")
    parts = contents.split(_FRONTMATTER_DELIMITER, maxsplit=2)
    if len(parts) != 3:
        raise ValueError("topic frontmatter is malformed")
    _, frontmatter_block, suffix = parts
    updated_frontmatter, replacements = _FRONTMATTER_STATUS_RE.subn(
        rf"\g<1>{next_status}",
        frontmatter_block,
        count=1,
    )
    if replacements != 1:
        raise ValueError("topic frontmatter is missing status field")
    return f"{_FRONTMATTER_DELIMITER}{updated_frontmatter}{_FRONTMATTER_DELIMITER}{suffix}"


def _render_topic_document(
    *,
    metadata_items: list[tuple[str, object]],
    body: str,
) -> str:
    lines = ["---"]
    for key, value in metadata_items:
        if isinstance(value, list):
            lines.append(f"{key}:")
            for item in value:
                lines.append(f"  - {item}")
            continue
        lines.append(f"{key}: {value}")
    lines.extend(["---", "", body, ""])
    return "\n".join(lines)


def _normalize_mutable_topic_type(topic_type: str) -> str:
    normalized = _normalize_optional_topic_type(topic_type)
    if normalized is None or normalized not in _MANUAL_MUTABLE_TOPIC_DIRECTORIES:
        raise ValueError("manual mutation is not allowed for this topic type")
    return normalized


def _normalize_optional_topic_type(topic_type: str | None) -> str | None:
    if topic_type is None:
        return None
    normalized = topic_type.strip().lower()
    return normalized or None


def _normalize_optional_status(status: str | None) -> str | None:
    if status is None:
        return None
    return _normalize_status(status)


def _normalize_status(status: str) -> str:
    normalized = status.strip().lower()
    if normalized not in {"active", "archived"}:
        raise ValueError("unsupported topic status")
    return normalized


def _normalize_directory_name(directory_name: str) -> str:
    normalized = directory_name.strip().lower()
    if normalized not in _LISTABLE_TOPIC_DIRECTORIES:
        raise ValueError("unsupported topic directory")
    return normalized


def _resolved_slug(*, slug: str | None, name: str, description: str) -> str:
    if slug is not None and slug.strip():
        return _slugify(slug)
    candidate = _slugify(name)[:48]
    if candidate:
        return candidate
    return f"topic-{hashlib.sha1(description.encode('utf-8')).hexdigest()[:10]}"


def _slugify(raw_value: str) -> str:
    normalized = normalize_text(raw_value).lower()
    slug = _SLUG_SANITIZE_RE.sub("-", normalized).strip("-")
    return slug or "topic"


def _maybe_rebuild_pinned_profile(scope: MemoryScope, *, topic_type: str) -> None:
    if topic_type in _PINNED_TOPIC_TYPES:
        rebuild_pinned_profile(scope)


def _metadata_str(metadata: dict[str, str | list[str]], key: str) -> str | None:
    value = metadata.get(key)
    if isinstance(value, list):
        return None
    return value


def _metadata_list(metadata: dict[str, str | list[str]], key: str) -> list[str]:
    value = metadata.get(key)
    if isinstance(value, list):
        return value
    return []


def _utc_now_isoformat() -> str:
    return datetime.now(tz=UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
