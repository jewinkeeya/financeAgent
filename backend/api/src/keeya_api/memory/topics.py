"""topic manifest 扫描与解析工具。

本模块负责从企业 topic 目录中读取 Markdown 文件的 frontmatter，并产出
可供 recall 阶段消费的标准化 manifest 条目，让 recall 先看轻量元数据，
再按需读取少量正文。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from keeya_api.memory.scope import MemoryScope


@dataclass(frozen=True, slots=True)
class TopicManifestEntry:
    """从 topic Markdown 文件中提取出的标准化 manifest 元数据。"""

    slug: str
    path: Path
    relative_path: str
    name: str
    description: str
    topic_type: str
    company_id: str | None
    status: str
    updated_at: str | None
    tags: tuple[str, ...]
    mtime: float


@dataclass(frozen=True, slots=True)
class MemoryTopicDefinition:
    """受控 memory topic 的写回 schema。

    这里是写回链路的 schema 中枢，只描述 topic 名称、目录、payload
    最小字段和幂等身份字段；recall 仍只读取 Markdown frontmatter，不消费这些
    写回定义，避免本任务把 20260417-17 的 prompt/runtime 注入提前接入。
    """

    topic: str
    topic_type: str
    schema_version: int
    scope: str
    directory_name: str
    required_payload_fields: tuple[str, ...]
    identity_fields: tuple[str, ...]
    payload_schema: Mapping[str, object]


OCR_VENDOR_ALIAS_TOPIC: Final[str] = "ocr.vendor_alias"
OCR_INVOICE_LAYOUT_TOPIC: Final[str] = "ocr.invoice_layout"
BANK_FORMAT_SIGNATURE_TOPIC: Final[str] = "bank.format_signature"

_TOPIC_DEFINITIONS: Final[tuple[MemoryTopicDefinition, ...]] = (
    MemoryTopicDefinition(
        topic=OCR_VENDOR_ALIAS_TOPIC,
        topic_type="vendor_alias",
        schema_version=1,
        scope="company",
        directory_name="vendors",
        required_payload_fields=("vendor_name", "normalized_alias", "confidence"),
        identity_fields=("vendor_name", "normalized_alias"),
        payload_schema={
            "type": "object",
            "required": ["vendor_name", "normalized_alias", "confidence"],
            "properties": {
                "vendor_name": {"type": "string"},
                "normalized_alias": {"type": "string"},
                "confidence": {"type": "number"},
            },
            "additionalProperties": True,
        },
    ),
    MemoryTopicDefinition(
        topic=OCR_INVOICE_LAYOUT_TOPIC,
        topic_type="invoice_layout",
        schema_version=1,
        scope="company",
        directory_name="invoices",
        required_payload_fields=("siret", "layout_signature", "field_offsets"),
        identity_fields=("siret", "layout_signature"),
        payload_schema={
            "type": "object",
            "required": ["siret", "layout_signature", "field_offsets"],
            "properties": {
                "siret": {"type": "string"},
                "layout_signature": {"type": "string"},
                "field_offsets": {"type": "object"},
            },
            "additionalProperties": True,
        },
    ),
    MemoryTopicDefinition(
        topic=BANK_FORMAT_SIGNATURE_TOPIC,
        topic_type="bank_format",
        schema_version=1,
        scope="company",
        directory_name="banks",
        required_payload_fields=(
            "bank_brand",
            "account_pattern",
            "header_signature",
            "parser_used",
        ),
        identity_fields=(
            "bank_brand",
            "account_pattern",
            "header_signature",
            "parser_used",
        ),
        payload_schema={
            "type": "object",
            "required": [
                "bank_brand",
                "account_pattern",
                "header_signature",
                "parser_used",
            ],
            "properties": {
                "bank_brand": {"type": "string"},
                "account_pattern": {"type": "string"},
                "header_signature": {"type": "string"},
                "parser_used": {"type": "string"},
            },
            "additionalProperties": True,
        },
    ),
)

_TOPIC_DEFINITIONS_BY_TOPIC: Final[dict[str, MemoryTopicDefinition]] = {
    definition.topic: definition for definition in _TOPIC_DEFINITIONS
}


def list_memory_topic_definitions() -> tuple[MemoryTopicDefinition, ...]:
    """列出当前允许 checker 写回的受控 memory topic。"""

    return _TOPIC_DEFINITIONS


def get_memory_topic_definition(topic: str) -> MemoryTopicDefinition:
    """读取单个受控写回 topic 定义。"""

    try:
        return _TOPIC_DEFINITIONS_BY_TOPIC[topic]
    except KeyError as exc:
        raise ValueError(f"unsupported memory topic: {topic}") from exc


def scan_topic_manifests(scope: MemoryScope) -> list[TopicManifestEntry]:
    """扫描并标准化企业 scope 下全部有效 topic manifest。"""

    manifests: list[TopicManifestEntry] = []
    for path in sorted(scope.topics_root.rglob("*.md")):
        if path.name == "MEMORY.md":
            continue
        try:
            metadata, _ = parse_topic_file(path)
        except OSError:
            continue
        description = _metadata_str(metadata, "description")
        topic_type = _metadata_str(metadata, "type")
        if not description or not topic_type:
            continue
        manifests.append(
            TopicManifestEntry(
                slug=path.stem,
                path=path,
                relative_path=str(path.relative_to(scope.company_root)),
                name=_metadata_str(metadata, "name", default=path.stem) or path.stem,
                description=description,
                topic_type=topic_type,
                company_id=_metadata_optional_str(metadata, "company_id"),
                status=_metadata_str(metadata, "status", default="active") or "active",
                updated_at=_metadata_optional_str(metadata, "updated_at"),
                tags=tuple(_metadata_list(metadata, "tags")),
                mtime=path.stat().st_mtime,
            )
        )

    return sorted(
        manifests,
        key=lambda item: (_updated_at_sort_key(item.updated_at), item.mtime, item.slug),
        reverse=True,
    )


def parse_topic_file(path: Path) -> tuple[dict[str, str | list[str]], str]:
    """从 Markdown 文件中解析 topic frontmatter 与正文。

    Returns:
        一个二元组：`frontmatter metadata` 与去掉 frontmatter 后的正文内容。
    """

    contents = path.read_text(encoding="utf-8")
    if not contents.startswith("---\n"):
        return {}, contents

    parts = contents.split("---\n", maxsplit=2)
    if len(parts) != 3:
        return {}, contents
    _, frontmatter_block, body = parts
    metadata = _parse_frontmatter(frontmatter_block.strip("\n").splitlines())
    return metadata, body.lstrip("\n")


def read_topic_excerpt(path: Path, *, max_lines: int = 40, max_bytes: int = 4096) -> str:
    """从 topic 正文读取有界摘要，供 prompt 注入使用。"""

    _, body = parse_topic_file(path)
    body_lines = body.splitlines()[:max_lines]
    excerpt = "\n".join(body_lines).strip()
    encoded_excerpt = excerpt.encode("utf-8")
    if len(encoded_excerpt) <= max_bytes:
        return excerpt
    return encoded_excerpt[:max_bytes].decode("utf-8", errors="ignore").rstrip()


def _parse_frontmatter(lines: list[str]) -> dict[str, str | list[str]]:
    """解析 memory topic 使用的最小 YAML 风格 frontmatter。"""

    metadata: dict[str, str | list[str]] = {}
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        key, separator, raw_value = line.partition(":")
        if not separator:
            index += 1
            continue
        value = raw_value.strip()
        if not value:
            list_values: list[str] = []
            next_index = index + 1
            while next_index < len(lines) and lines[next_index].startswith("  - "):
                list_values.append(lines[next_index][4:].strip())
                next_index += 1
            metadata[key.strip()] = list_values
            index = next_index
            continue
        metadata[key.strip()] = value.strip("\"'")
        index += 1
    return metadata


def _metadata_str(
    metadata: dict[str, str | list[str]],
    key: str,
    *,
    default: str | None = None,
) -> str | None:
    """读取必填的标量 metadata 字段。"""

    value = metadata.get(key, default)
    if isinstance(value, list):
        return default
    return value


def _metadata_optional_str(
    metadata: dict[str, str | list[str]],
    key: str,
) -> str | None:
    """读取可选的标量 metadata 字段。"""

    value = metadata.get(key)
    if isinstance(value, list):
        return None
    return value


def _metadata_list(
    metadata: dict[str, str | list[str]],
    key: str,
) -> list[str]:
    """读取列表类型的 metadata 字段。"""

    value = metadata.get(key)
    if isinstance(value, list):
        return value
    return []


def _updated_at_sort_key(raw_value: str | None) -> datetime:
    """把可选更新时间文本转换为可排序的时间值。"""

    if raw_value is None:
        return datetime.fromtimestamp(0, tz=UTC)
    try:
        return datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.fromtimestamp(0, tz=UTC)
