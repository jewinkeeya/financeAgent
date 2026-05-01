"""topic recall 工具。

本模块根据用户查询从企业 topic 清单中筛选并排序召回结果，并把召回结果
写回 session working set，供后续提示词或业务逻辑消费，落实 PRD 中
“先看 metadata、再读少量正文”的 recall 策略。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from keeya_api.memory.files import write_working_set_payload
from keeya_api.memory.scope import MemoryScope
from keeya_api.memory.topics import TopicManifestEntry, read_topic_excerpt, scan_topic_manifests

_MAX_RECALL_BYTES = 60_000
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]{1,}")
_WEAK_INPUTS = {"ok", "okay", "continue", "继续", "好的", "收到", "hi", "hello", "嗯"}


@dataclass(frozen=True, slots=True)
class TopicRecallHit:
    """可直接供下游消费的 memory topic recall 命中结果。"""

    slug: str
    relative_path: str
    topic_type: str
    description: str
    excerpt: str
    updated_at: str | None
    score: int


@dataclass(frozen=True, slots=True)
class _ScoredTopicManifest:
    """metadata 阶段筛出的候选 topic。

    中文注释：
    1. PRD10 要求 recall 先看轻量 metadata，再只读取少量正文；
    2. 因此这里单独保存 manifest + score，确保排序阶段完全基于 frontmatter /
       路径 / tag 等轻量信息完成；
    3. 只有最终入选的少量候选，才会继续读取正文 excerpt，避免把大量 topic body
       提前读进运行时。
    """

    manifest: TopicManifestEntry
    score: int


def recall_topics(
    scope: MemoryScope,
    *,
    query: str,
    already_surfaced: set[str],
    top_k: int,
    surfaced_bytes: int = 0,
) -> list[TopicRecallHit]:
    """为当前查询召回最相关的 topic。

    Args:
        scope: 当前 auth/session 派生出的 memory scope。
        query: 用户本轮查询文本。
        already_surfaced: 已经在当前上下文中展示过的 topic slug。
        top_k: 最多返回多少条 topic。
        surfaced_bytes: 当前上下文已累计注入的 memory 字节数。

    Returns:
        按相关度和更新时间排序后的 recall 命中列表。
    """

    if surfaced_bytes >= _MAX_RECALL_BYTES:
        return []
    if _is_weak_query(query):
        return []

    query_tokens = _tokenize(query)
    scored_candidates: list[_ScoredTopicManifest] = []
    for manifest in scan_topic_manifests(scope):
        if manifest.status != "active":
            continue
        if manifest.company_id not in {None, scope.company_id}:
            continue
        if manifest.slug in already_surfaced:
            continue

        score = _score_manifest(manifest, query_tokens)
        if score <= 0:
            continue

        scored_candidates.append(
            _ScoredTopicManifest(
                manifest=manifest,
                score=score,
            )
        )

    selected_candidates = sorted(
        scored_candidates,
        key=lambda item: (
            item.score,
            _updated_at_sort_key(item.manifest.updated_at),
            item.manifest.slug,
        ),
        reverse=True,
    )[:top_k]
    hits: list[TopicRecallHit] = []
    for candidate in selected_candidates:
        manifest = candidate.manifest
        hits.append(
            TopicRecallHit(
                slug=manifest.slug,
                relative_path=manifest.relative_path,
                topic_type=manifest.topic_type,
                description=manifest.description,
                # 中文注释：正文 excerpt 只允许在最终入选阶段读取，严格对应
                # PRD10 “先扫 metadata、再读少量正文”的两段式 recall。
                excerpt=read_topic_excerpt(manifest.path),
                updated_at=manifest.updated_at,
                score=candidate.score,
            )
        )
    return hits


def write_recalled_memory(scope: MemoryScope, hits: Iterable[TopicRecallHit]) -> Path:
    """把召回命中持久化到当前 session 的 `recalled-memory` working set。"""

    payload = [
        {
            "slug": hit.slug,
            "relative_path": hit.relative_path,
            "topic_type": hit.topic_type,
            "description": hit.description,
            "excerpt": hit.excerpt,
            "updated_at": hit.updated_at,
            "score": hit.score,
        }
        for hit in hits
    ]
    return write_working_set_payload(
        scope.session_root / "recalled-memory.md",
        title="Recalled Memory",
        payload=payload,
    )


def _is_weak_query(query: str) -> bool:
    """判断查询是否过弱，不值得触发 memory recall。"""

    normalized_query = " ".join(_tokenize(query)).strip().lower()
    if not normalized_query:
        return True
    if normalized_query in _WEAK_INPUTS:
        return True
    return False


def _tokenize(text: str) -> list[str]:
    """把中英文混合文本切分为标准化 recall token。"""

    return [token.lower() for token in _TOKEN_PATTERN.findall(text.lower()) if token.strip()]


def _score_manifest(manifest: TopicManifestEntry, query_tokens: list[str]) -> int:
    """使用简单加权启发式为 manifest 与查询 token 计算相关度。"""

    searchable_parts = [
        manifest.slug.lower(),
        manifest.relative_path.lower(),
        manifest.name.lower(),
        manifest.description.lower(),
        " ".join(tag.lower() for tag in manifest.tags),
    ]
    score = 0
    for token in query_tokens:
        for part_index, searchable_part in enumerate(searchable_parts):
            if token not in searchable_part:
                continue
            if part_index == 3:
                score += 8
            elif part_index in {0, 1}:
                score += 6
            elif part_index == 2:
                score += 5
            else:
                score += 4
    if query_tokens and all(token in manifest.description.lower() for token in query_tokens):
        score += 3
    return score


def _updated_at_sort_key(raw_value: str | None) -> datetime:
    """把可选 ISO 时间文本转换为可排序的时间值。"""

    if raw_value is None:
        return datetime.fromtimestamp(0, tz=UTC)
    try:
        return datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.fromtimestamp(0, tz=UTC)
