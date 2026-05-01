"""企业级 file-based memory consolidation helper。

本模块负责当前阶段最小可控的真实整理动作：
1. 按 topic identity 归档重复 active topic；
2. 刷新 `MEMORY.md` 各 section hook；
3. 返回稳定 summary 供 worker bookkeeping 使用。

它不会自动提炼新的长期事实，也不会修改业务数据或跨 company 目录。
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from keeya_api.memory.consolidation_advanced import (
    archive_conflicting_topics,
    normalize_relative_dates_in_topics,
    promote_repeated_session_signals,
)
from keeya_api.memory.files import ensure_memory_workspace
from keeya_api.memory.history_summaries import refresh_company_session_history_summaries
from keeya_api.memory.pinned_profile import rebuild_pinned_profile
from keeya_api.memory.scope import MemoryScope
from keeya_api.memory.topics import parse_topic_file, scan_topic_manifests
from keeya_api.utils.text import normalize_text

_SECTION_HEADER_RE = re.compile(r"^##\s+", re.MULTILINE)
_FRONTMATTER_DELIMITER = "---\n"
_FRONTMATTER_STATUS_RE = re.compile(r"^(status:\s*)([^\n]+)$", re.MULTILINE)
_INDEX_DIRECTORIES = (
    "rules",
    "vendors",
    "invoices",
    "banks",
    "user",
    "feedback",
    "project",
    "reference",
)


def consolidate_company_memory(scope: MemoryScope) -> str:
    """执行一次 deterministic company memory consolidation。"""

    ensure_memory_workspace(scope)
    promoted_topics = promote_repeated_session_signals(scope)
    normalized_topics = normalize_relative_dates_in_topics(scope)
    archived_duplicates = 0
    # 当前阶段只对 PRD 明确列出的可结构化 topic 做去重归档；
    # 不做开放式“猜测归并”，避免把长期记忆误合并成错误事实。
    for directory_name in ("rules", "vendors", "invoices", "banks"):
        archived_duplicates += _archive_duplicate_topics(scope, directory_name=directory_name)
    archived_conflicts = archive_conflicting_topics(scope)
    # 整理结束后统一重写 MEMORY.md hook，让中期/长期索引始终反映
    # 当前 active/archived topic 的真实文件状态，而不是依赖人工维护。
    refreshed_sections = _refresh_memory_index(scope)
    # 中文注释：PRD10 的定时梳理场景除了 topic 去重/归档，还要求把企业级
    # 的衍生层产物一起维护起来。这里统一回填历史摘要与 pinned profile，
    # 让 scheduler 触发后能修复旧 session、旧 topic 尚未生成衍生产物的缺口。
    refreshed_history_summaries = refresh_company_session_history_summaries(scope)
    pinned_profile_entries = rebuild_pinned_profile(scope)
    topic_count = len(scan_topic_manifests(scope))
    return (
        "consolidated "
        f"{topic_count} topic manifests, promoted {promoted_topics} session-signal topics, "
        f"archived {archived_duplicates} duplicate topics, "
        f"archived {archived_conflicts} conflicting topics, "
        f"normalized {normalized_topics} relative-date topics, "
        f"refreshed {refreshed_sections} memory index sections, "
        f"refreshed {refreshed_history_summaries} session history summaries, "
        f"rebuilt pinned profile with {pinned_profile_entries} entries"
    )


def _archive_duplicate_topics(scope: MemoryScope, *, directory_name: str) -> int:
    groups: dict[tuple[str, ...], list[tuple[Path, dict[str, str | list[str]]]]] = defaultdict(list)
    for path in sorted((scope.topics_root / directory_name).glob("*.md")):
        metadata, _body = parse_topic_file(path)
        if str(metadata.get("status", "active")).strip().lower() != "active":
            continue
        identity = _topic_identity(directory_name=directory_name, metadata=metadata)
        if identity is None:
            continue
        groups[identity].append((path, metadata))

    archived_count = 0
    for candidates in groups.values():
        if len(candidates) < 2:
            continue
        sorted_candidates = sorted(
            candidates,
            key=lambda item: (
                _updated_at_sort_key(item[1].get("updated_at")),
                item[0].stat().st_mtime,
                item[0].stem,
            ),
            reverse=True,
        )
        for path, _metadata in sorted_candidates[1:]:
            _archive_topic_in_place(path)
            archived_count += 1
    return archived_count


def _topic_identity(
    *,
    directory_name: str,
    metadata: dict[str, str | list[str]],
) -> tuple[str, ...] | None:
    if directory_name == "rules":
        counterparty = normalize_text(_metadata_str(metadata, "counterparty_normalized"))
        industry = (_metadata_str(metadata, "industry_type") or "generic").strip().lower()
        if not counterparty:
            return None
        return (directory_name, counterparty, industry)
    if directory_name == "vendors":
        vendor_name = normalize_text(_metadata_str(metadata, "vendor_name"))
        normalized_alias = normalize_text(_metadata_str(metadata, "normalized_alias"))
        if not vendor_name or not normalized_alias:
            return None
        return (directory_name, vendor_name, normalized_alias)
    if directory_name == "invoices":
        siret = (_metadata_str(metadata, "siret") or "").strip()
        layout_signature = (_metadata_str(metadata, "layout_signature") or "").strip()
        if not siret or not layout_signature:
            return None
        return (directory_name, siret, layout_signature)
    if directory_name == "banks":
        bank_brand = (_metadata_str(metadata, "bank_brand") or "").strip().lower()
        account_pattern = (_metadata_str(metadata, "account_pattern") or "").strip().lower()
        header_signature = (_metadata_str(metadata, "header_signature") or "").strip().lower()
        parser_used = (_metadata_str(metadata, "parser_used") or "").strip().lower()
        if not bank_brand or not account_pattern or not header_signature or not parser_used:
            return None
        return (directory_name, bank_brand, account_pattern, header_signature, parser_used)
    return None


def _archive_topic_in_place(path: Path) -> None:
    contents = path.read_text(encoding="utf-8")
    if not contents.startswith(_FRONTMATTER_DELIMITER):
        return
    parts = contents.split(_FRONTMATTER_DELIMITER, maxsplit=2)
    if len(parts) != 3:
        return
    _, frontmatter_block, suffix = parts
    updated_frontmatter, replacements = _FRONTMATTER_STATUS_RE.subn(
        r"\g<1>archived",
        frontmatter_block,
        count=1,
    )
    if replacements != 1:
        return
    path.write_text(
        f"{_FRONTMATTER_DELIMITER}{updated_frontmatter}{_FRONTMATTER_DELIMITER}{suffix}",
        encoding="utf-8",
    )


def _refresh_memory_index(scope: MemoryScope) -> int:
    memory_index_path = scope.company_root / "MEMORY.md"
    contents = memory_index_path.read_text(encoding="utf-8")
    refreshed_sections = 0
    for directory_name in _INDEX_DIRECTORIES:
        section_lines = _build_section_lines(scope, directory_name=directory_name, status="active")
        contents = _replace_memory_section(
            contents,
            title=f"## {directory_name}",
            section_lines=section_lines or ["- pending"],
        )
        refreshed_sections += 1
    archived_lines = _build_archived_section_lines(scope)
    contents = _replace_memory_section(
        contents,
        title="## archived",
        section_lines=archived_lines or ["- pending"],
    )
    memory_index_path.write_text(contents, encoding="utf-8")
    return refreshed_sections + 1


def _build_section_lines(
    scope: MemoryScope,
    *,
    directory_name: str,
    status: str,
) -> list[str]:
    lines: list[str] = []
    for path in sorted((scope.topics_root / directory_name).glob("*.md")):
        metadata, _body = parse_topic_file(path)
        if str(metadata.get("status", "active")).strip().lower() != status:
            continue
        description = _metadata_str(metadata, "description") or path.stem
        lines.append(f"- {path.relative_to(scope.company_root)}: {description}")
    return lines


def _build_archived_section_lines(scope: MemoryScope) -> list[str]:
    lines: list[str] = []
    for directory_name in _INDEX_DIRECTORIES:
        lines.extend(_build_section_lines(scope, directory_name=directory_name, status="archived"))
    return sorted(lines)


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


def _metadata_str(metadata: dict[str, str | list[str]], key: str) -> str | None:
    value = metadata.get(key)
    if isinstance(value, list) or value is None:
        return None
    return str(value)


def _updated_at_sort_key(raw_value: str | list[str] | None) -> datetime:
    if raw_value is None or isinstance(raw_value, list):
        return datetime.fromtimestamp(0, tz=UTC)
    try:
        return datetime.fromisoformat(str(raw_value).replace("Z", "+00:00"))
    except ValueError:
        return datetime.fromtimestamp(0, tz=UTC)
