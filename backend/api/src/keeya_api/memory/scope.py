"""memory scope 推导工具。

本模块把 `AuthContext` 转换为文件系统级 memory scope，确保不同企业、
角色、分享态和 session 之间的 working set 不会相互污染，并为 topic
共享目录与 session 隔离目录提供统一的路径真相源。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from keeya_contracts.auth import AuthContext, ShareScopeContract

_UNSAFE_PATH_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True, slots=True)
class MemoryScope:
    """Wave C memory 运行时使用的文件系统 scope 视图。"""

    root: Path
    company_id: str
    actor_id: str
    role: str
    channel: str
    session_id_raw: str
    share_scope_key: str
    scope_key: str
    scope_digest: str
    company_root: Path
    topics_root: Path
    sessions_root: Path
    session_root: Path


def build_memory_scope(auth_context: AuthContext, *, root: Path) -> MemoryScope:
    """为当前鉴权上下文构造稳定且可复现的 memory scope。

    Args:
        auth_context: 已完成鉴权恢复的上下文。
        root: memory 子系统运行时根目录。

    Returns:
        包含 company/session/topic 路径和 scope digest 的 `MemoryScope`。
    """

    share_scope_key = _serialize_share_scope(auth_context.share_scope)
    scope_key = "|".join(
        [
            auth_context.company_id,
            auth_context.actor_id,
            auth_context.role.value,
            auth_context.channel.value,
            share_scope_key,
            auth_context.session_id.raw,
        ]
    )
    scope_digest = hashlib.sha1(scope_key.encode("utf-8")).hexdigest()[:12]
    company_root = root / "companies" / _sanitize_path_segment(auth_context.company_id)
    topics_root = company_root / "topics"
    sessions_root = company_root / "sessions" / auth_context.channel.value

    # 同一个 raw session_id 在不同 role/share_scope 下必须进入不同目录，
    # 否则 external reviewer 或 share link 会复用内部成员的 working set。
    session_slug = _sanitize_path_segment(auth_context.session_id.raw)[:64] or "session"
    session_root = sessions_root / f"{session_slug}--{scope_digest}"

    return MemoryScope(
        root=root,
        company_id=auth_context.company_id,
        actor_id=auth_context.actor_id,
        role=auth_context.role.value,
        channel=auth_context.channel.value,
        session_id_raw=auth_context.session_id.raw,
        share_scope_key=share_scope_key,
        scope_key=scope_key,
        scope_digest=scope_digest,
        company_root=company_root,
        topics_root=topics_root,
        sessions_root=sessions_root,
        session_root=session_root,
    )


def build_company_maintenance_scope(company_id: str, *, root: Path) -> MemoryScope:
    """为企业级 housekeeping 构造 system 专用的合成 scope。

    resident scheduler 在全局扫描 company 目录时，并没有来自 API 鉴权链路的
    `AuthContext` 可以复用；但 worker 侧仍需要一份稳定的 `MemoryScope`
    来定位 company root、topics root 和受限的 system session root。
    这里故意把 actor / role / channel 固定成 system 语义，只用于后台维护：
    - company topics 仍然落在企业共享目录；
    - session root 落到 `system` channel 下，避免和真实用户 working set 混用；
    - share_scope 固定为 member，占位即可，不代表真实成员会话。
    """

    share_scope_key = "member"
    scope_key = "|".join(
        [
            company_id,
            "memory_scheduler",
            "system",
            "system",
            share_scope_key,
            "memory-housekeeping",
        ]
    )
    scope_digest = hashlib.sha1(scope_key.encode("utf-8")).hexdigest()[:12]
    company_root = root / "companies" / _sanitize_path_segment(company_id)
    topics_root = company_root / "topics"
    sessions_root = company_root / "sessions" / "system"
    session_root = sessions_root / f"memory-housekeeping--{scope_digest}"

    return MemoryScope(
        root=root,
        company_id=company_id,
        actor_id="memory_scheduler",
        role="system",
        channel="system",
        session_id_raw="memory-housekeeping",
        share_scope_key=share_scope_key,
        scope_key=scope_key,
        scope_digest=scope_digest,
        company_root=company_root,
        topics_root=topics_root,
        sessions_root=sessions_root,
        session_root=session_root,
    )


def _serialize_share_scope(share_scope: ShareScopeContract | None) -> str:
    """把 share scope 序列化为可参与 scope hash 的规范字符串。"""

    if share_scope is None:
        return "member"
    canonical_scope = {
        "share_link_id": share_scope.share_link_id,
        "scope_code": share_scope.scope_code,
        "permissions": sorted(share_scope.permissions),
        "resource_ids": sorted(share_scope.resource_ids),
        "reviewer_email": share_scope.reviewer_email,
        "expires_at": share_scope.expires_at,
    }
    return json.dumps(canonical_scope, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def _sanitize_path_segment(raw_value: str) -> str:
    """清洗任意文本，确保它可以安全地作为路径片段使用。"""

    return _UNSAFE_PATH_CHARS.sub("-", raw_value).strip("-")
