"""面向 API 的 memory runtime 编排入口。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from keeya_api.memory.bookkeeping import read_company_bookkeeping
from keeya_api.memory.config import load_memory_settings
from keeya_api.memory.files import ensure_memory_workspace
from keeya_api.memory.recall import TopicRecallHit, recall_topics, write_recalled_memory
from keeya_api.memory.scope import MemoryScope, build_memory_scope
from keeya_contracts.auth import AuthContext
from keeya_worker.runtime.memory import is_memory_scheduler_due, tick_memory_scheduler


@dataclass(frozen=True, slots=True)
class MemoryRuntimeScopeSummary:
    """供接口返回的 memory scope 摘要。"""

    company_id: str
    actor_id: str
    session_root: str
    topics_root: str


def get_runtime_status(auth_context: AuthContext) -> dict[str, object]:
    """返回当前请求对应的 memory runtime 状态快照。"""

    settings = load_memory_settings()
    scope = build_memory_scope(auth_context, root=settings.root)
    bookkeeping = read_company_bookkeeping(scope.company_root)
    now = datetime.now(UTC)

    return {
        "settings": {
            "root": str(settings.root),
            "enabled": settings.enabled,
            "recall_enabled": settings.recall_enabled,
            "consolidation_enabled": settings.consolidation_enabled,
            "scheduler_interval_minutes": settings.scheduler_interval_minutes,
            "company_scan_throttle_minutes": settings.company_scan_throttle_minutes,
            "min_hours_since_last_consolidation": settings.min_hours_since_last_consolidation,
            "min_touched_sessions": settings.min_touched_sessions,
            "lock_stale_hours": settings.lock_stale_hours,
        },
        "scope": _scope_summary(scope),
        "bookkeeping": {
            "path": str(bookkeeping.bookkeeping_path),
            "exists": bookkeeping.exists,
            "due": is_memory_scheduler_due(bookkeeping, settings=settings, now=now),
            "last_scanned_at": _serialize_datetime(bookkeeping.last_scanned_at),
            "last_consolidated_at": _serialize_datetime(bookkeeping.last_consolidated_at),
            "last_run_status": bookkeeping.last_run_status,
            "last_blocked_by": bookkeeping.last_blocked_by,
            "last_summary": bookkeeping.last_summary,
        },
    }


def run_recall_runtime(
    auth_context: AuthContext,
    *,
    query: str,
    top_k: int,
    already_surfaced: set[str],
    surfaced_bytes: int = 0,
) -> dict[str, object]:
    """执行一次 topic recall，并把结果写回当前 session working set。"""

    settings = load_memory_settings()
    scope = build_memory_scope(auth_context, root=settings.root)
    if not settings.enabled:
        return {
            "executed": False,
            "blocked_by": "feature_disabled",
            "hits": [],
            "recalled_memory_path": None,
            "scope": _scope_summary(scope),
        }
    if not settings.recall_enabled:
        return {
            "executed": False,
            "blocked_by": "recall_disabled",
            "hits": [],
            "recalled_memory_path": None,
            "scope": _scope_summary(scope),
        }

    ensure_memory_workspace(scope)
    hits = recall_topics(
        scope,
        query=query,
        already_surfaced=already_surfaced,
        top_k=top_k,
        surfaced_bytes=surfaced_bytes,
    )
    # 裁剪必须发生在写 `recalled-memory.md` 之前，而不是只改 HTTP 响应。
    # 否则 share/reviewer 虽然接口看到的是安全版本，但其独立 working set 里仍会落
    # 原始内部路径和长正文摘要，后续 prompt 装配或人工排查时都可能重新暴露敏感信息。
    hits = _apply_share_safe_recall_view(auth_context, hits)
    recalled_memory_path = write_recalled_memory(scope, hits)
    return {
        "executed": True,
        "blocked_by": None,
        "hits": [_serialize_hit(hit) for hit in hits],
        "recalled_memory_path": str(recalled_memory_path),
        "scope": _scope_summary(scope),
    }


def run_maintenance_tick(
    auth_context: AuthContext,
    *,
    force: bool = False,
) -> dict[str, object]:
    """触发一次企业级 memory maintenance tick。"""

    settings = load_memory_settings()
    scope = build_memory_scope(auth_context, root=settings.root)
    result = tick_memory_scheduler(
        scope,
        settings=settings,
        now=datetime.now(UTC),
        force=force,
    )
    return {
        "company_id": result.company_id,
        "run_status": result.run_status,
        "executed": result.executed,
        "blocked_by": result.blocked_by,
        "touched_sessions_since_last": result.touched_sessions_since_last,
        "bookkeeping_path": str(result.bookkeeping_path),
        "last_scanned_at": _serialize_datetime(result.last_scanned_at),
        "last_consolidated_at": _serialize_datetime(result.last_consolidated_at),
        "summary": result.summary,
    }


def _scope_summary(scope: MemoryScope) -> dict[str, object]:
    """把完整 `MemoryScope` 压缩成适合接口返回的摘要结构。"""

    return asdict(
        MemoryRuntimeScopeSummary(
            company_id=scope.company_id,
            actor_id=scope.actor_id,
            session_root=str(scope.session_root),
            topics_root=str(scope.topics_root),
        )
    )


def _serialize_hit(hit: TopicRecallHit) -> dict[str, Any]:
    """把 recall 命中对象序列化为接口响应 payload。"""

    return {
        "slug": hit.slug,
        "relative_path": hit.relative_path,
        "topic_type": hit.topic_type,
        "description": hit.description,
        "excerpt": hit.excerpt,
        "updated_at": hit.updated_at,
        "score": hit.score,
    }


def _apply_share_safe_recall_view(
    auth_context: AuthContext,
    hits: list[TopicRecallHit],
) -> list[TopicRecallHit]:
    """把 share/reviewer 的 recall payload 裁剪为仅含安全摘要的字段。

    PRD06 要求 external reviewer 在分享链路里看到的 memory topic 必须裁剪正文。
    当前 recall 命中默认会带内部 `relative_path` 和较长 `excerpt`，如果直接复用，
    等于把内部知识层结构和更多正文暴露给分享面。这里因此只在 share_scope 非空时：
    - 清空内部路径；
    - 把 excerpt 收敛到单行短摘要；
    internal owner/finance 的既有 recall 行为保持不变。
    """

    if auth_context.share_scope is None:
        return hits
    return [
        TopicRecallHit(
            slug=hit.slug,
            relative_path="",
            topic_type=hit.topic_type,
            description=hit.description,
            excerpt=_clip_share_excerpt(hit.excerpt),
            updated_at=hit.updated_at,
            score=hit.score,
        )
        for hit in hits
    ]


def _clip_share_excerpt(excerpt: str) -> str:
    """把 share/reviewer 可见的正文摘要裁剪为保守的单行说明。"""

    # 这里故意只保留首行短摘要，避免把 topic body 的后续行原样暴露给 reviewer。
    # 长度上限保持保守，目标是让 share 面只拿到“这条规则大致讲什么”，而不是可复用的
    # 内部知识正文。owner/finance 不走这个分支，因此既有 internal recall 体验不变。
    first_line = excerpt.splitlines()[0].strip() if excerpt else ""
    if len(first_line) <= 160:
        return first_line
    return first_line[:160].rstrip() + "..."


def _serialize_datetime(value: datetime | None) -> str | None:
    if value is None:
        return None
    normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return normalized.astimezone(UTC).isoformat().replace("+00:00", "Z")
