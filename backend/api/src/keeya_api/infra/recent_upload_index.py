"""主聊天最近上传 SourceFile 的轻量索引。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from importlib import import_module
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from keeya_api.infra.database import get_engine

_IndexKey = tuple[str, str, str]
_RECENT_UPLOADS: dict[_IndexKey, datetime] = {}


def clear() -> None:
    """清空进程内索引，测试和进程重置时使用。"""

    _RECENT_UPLOADS.clear()


def push(
    *,
    company_id: str,
    actor_id: str,
    source_file_id: str,
    uploaded_at: datetime | None = None,
) -> None:
    """记录当前进程内 actor 最近上传过的 SourceFile。"""

    normalized_source_file_id = source_file_id.strip()
    if not company_id.strip() or not actor_id.strip() or not normalized_source_file_id:
        return

    # 这里的内存索引只作为聊天追问的短时提示，不作为业务真相源。
    # 真正的授权边界仍由后续 source_files company/uploader 查询重新校验。
    _RECENT_UPLOADS[(company_id, actor_id, normalized_source_file_id)] = _normalize_datetime(
        uploaded_at or datetime.now(tz=UTC)
    )


def list_recent(
    *,
    company_id: str,
    actor_id: str,
    uploader_id: str | None = None,
    window_sec: int = 300,
    limit: int = 5,
    now: datetime | None = None,
) -> list[str]:
    """列出同一 company/actor 在窗口内最近上传的 source_file_id。"""

    if not company_id.strip() or not actor_id.strip() or limit <= 0 or window_sec <= 0:
        return []

    current_time = _normalize_datetime(now or datetime.now(tz=UTC))
    cutoff = current_time - timedelta(seconds=window_sec)
    memory_ids = _list_recent_from_memory(
        company_id=company_id,
        actor_id=actor_id,
        cutoff=cutoff,
        limit=limit,
    )
    db_ids = _list_recent_from_db(
        company_id=company_id,
        uploader_id=uploader_id,
        cutoff=cutoff,
        limit=limit,
    )
    return _dedupe_preserving_order([*memory_ids, *db_ids])[:limit]


def _list_recent_from_memory(
    *,
    company_id: str,
    actor_id: str,
    cutoff: datetime,
    limit: int,
) -> list[str]:
    expired_keys: list[_IndexKey] = []
    rows: list[tuple[datetime, str]] = []
    for (entry_company_id, entry_actor_id, source_file_id), uploaded_at in _RECENT_UPLOADS.items():
        if entry_company_id == company_id and entry_actor_id == actor_id and uploaded_at >= cutoff:
            rows.append((uploaded_at, source_file_id))
            continue
        if entry_company_id == company_id and entry_actor_id == actor_id and uploaded_at < cutoff:
            expired_keys.append((entry_company_id, entry_actor_id, source_file_id))

    # 过期清理只针对当前 actor/company，避免本次查询顺手影响其他会话的
    # 可观测行为；跨进程同步后续如需做 Redis TTL，再把这里替换掉。
    for expired_key in expired_keys:
        _RECENT_UPLOADS.pop(expired_key, None)

    rows.sort(key=lambda item: (item[0], item[1]))
    return [source_file_id for _, source_file_id in rows[-limit:]]


def _list_recent_from_db(
    *,
    company_id: str,
    uploader_id: str | None,
    cutoff: datetime,
    limit: int,
) -> list[str]:
    if uploader_id is None or not uploader_id.strip():
        return []

    source_files = _source_files_table()
    query = (
        select(source_files.c.id)
        .where(
            source_files.c.company_id == company_id,
            source_files.c.uploader_id == uploader_id,
            source_files.c.created_at >= cutoff,
        )
        .order_by(source_files.c.created_at.desc(), source_files.c.id.desc())
        .limit(limit)
    )

    try:
        engine = get_engine()
        with engine.begin() as connection:
            rows = connection.execute(query).scalars().all()
    except SQLAlchemyError:
        # 最近上传兜底不能让聊天主链路因为只读索引失败而崩溃；
        # 无法证明来源时宁可返回空列表，让 orchestrator 维持缺文件阻断。
        return []

    return [str(source_file_id) for source_file_id in reversed(rows)]


def _dedupe_preserving_order(source_file_ids: list[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for source_file_id in source_file_ids:
        if source_file_id in seen:
            continue
        seen.add(source_file_id)
        deduped.append(source_file_id)
    return deduped


def _normalize_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _source_files_table() -> Any:
    # 运行时解析 migrations.schema，避免从仓库根目录单文件 mypy 时把
    # migrations 误判为未带 py.typed 的第三方包；不改变正式 schema 来源。
    schema = cast(Any, import_module("migrations.schema"))
    return schema.source_files
