"""统一处理 `actor_id` / `user_id` 别名关系的鉴权辅助函数。

中文说明：
审批、任务和聊天等链路都会遇到“同一自然人跨端登录后身份键不同”的情况：
1. Desktop/Web 常直接使用内部 `user_id` 作为 `actor_id`。
2. Teams/Bot 侧 `actor_id` 可能是 Graph/Teams 用户标识，而 `user_id` 才是企业成员主键。

这类场景下，业务上的“是不是同一个人”不能只用单一 `actor_id` 比较，
否则会把同一用户的跨端查看、补件、草稿保存误判成越权。
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import or_, select
from sqlalchemy.engine import Connection

from keeya_contracts.auth import AuthContext
from migrations.schema import teams_user_bindings


def resolve_auth_actor_ids(auth_context: AuthContext) -> tuple[str, ...]:
    """返回当前认证上下文代表的全部稳定身份键。

    返回值按“运行时 actor_id -> canonical user_id”的顺序去重，方便调用方：
    1. 保留当前请求的原始 actor_id，兼容历史审批日志/草稿里已经写入的旧值。
    2. 若存在 `user_id`，再补充 canonical user id，兼容跨端切换后的新值。
    """

    ordered_ids: list[str] = []
    for candidate in (auth_context.actor_id, auth_context.user_id):
        normalized = _normalized_actor_id(candidate)
        if normalized is None or normalized in ordered_ids:
            continue
        ordered_ids.append(normalized)
    return tuple(ordered_ids)


def canonical_auth_user_id(auth_context: AuthContext) -> str:
    """返回用于业务归属持久化的 canonical 用户标识。

    审批单 `applicant_id`、草稿幂等键这类“同一用户跨端应稳定一致”的字段
    优先写入 `user_id`；只有在当前请求还无法解析 `user_id` 时才回退到 `actor_id`。
    """

    return auth_context.user_id or auth_context.actor_id


def canonical_company_actor_id(
    connection: Connection,
    *,
    company_id: str,
    actor_id: object,
) -> str | None:
    """把公司内 actor 标识归一到稳定 user_id；无法解析时回退原值。

    这个 helper 只用于“业务归属 / 只读权限”判断：
    - 若审批单或动作日志里写入的是 Teams actor_id，则回写到绑定的 `user_id`。
    - 若本来就是内部 `user_id`，保持不变。
    - 若当前公司下没有 binding，则维持原值，避免把未知 actor 误映射到别的用户。
    """

    normalized = _normalized_actor_id(actor_id)
    if normalized is None:
        return None
    row = (
        connection.execute(
            select(teams_user_bindings.c.user_id).where(
                teams_user_bindings.c.company_id == company_id,
                teams_user_bindings.c.teams_user_id == normalized,
            )
        )
        .mappings()
        .one_or_none()
    )
    resolved_user_id = _normalized_actor_id(row.get("user_id")) if row is not None else None
    return resolved_user_id or normalized


def canonical_company_actor_id_map(
    connection: Connection,
    *,
    company_id: str,
    actor_ids: Iterable[object],
) -> dict[str, str]:
    """批量把公司内 actor 标识归一到稳定 user_id。

    审批详情时间线会同时处理申请人、财务、老板等多个动作人。逐个调用
    `canonical_company_actor_id` 会把每个动作日志都变成一次 SQL；这里按当前
    detail 请求一次性展开，返回值的 key 是传入的非空 actor_id，value 是可展示和
    权限判断使用的 canonical id。
    """

    ordered_ids: list[str] = []
    for candidate in actor_ids:
        normalized = _normalized_actor_id(candidate)
        if normalized is None or normalized in ordered_ids:
            continue
        ordered_ids.append(normalized)
    if not ordered_ids:
        return {}

    rows = (
        connection.execute(
            select(
                teams_user_bindings.c.teams_user_id,
                teams_user_bindings.c.user_id,
            ).where(
                teams_user_bindings.c.company_id == company_id,
                teams_user_bindings.c.teams_user_id.in_(tuple(ordered_ids)),
            )
        )
        .mappings()
        .all()
    )
    mapped_user_ids = {
        str(row["teams_user_id"]): str(row["user_id"])
        for row in rows
        if _normalized_actor_id(row.get("teams_user_id")) is not None
        and _normalized_actor_id(row.get("user_id")) is not None
    }
    return {
        actor_id: mapped_user_ids.get(actor_id, actor_id)
        for actor_id in ordered_ids
    }


def expand_company_actor_ids(
    connection: Connection,
    *,
    company_id: str,
    actor_ids: Iterable[object],
) -> tuple[str, ...]:
    """返回公司维度下与给定 actor 集合等价的全部身份键。

    中文说明：
    它会把“内部 user_id <-> Teams user id”双向展开，适合做回看权限：
    1. 当前 viewer 是 Desktop `user_id`，也要能命中历史 Teams `approver_id`。
    2. 当前 viewer 是 Teams `actor_id`，也要能命中历史主表里的 `user_id`。
    """

    ordered_ids: list[str] = []
    for candidate in actor_ids:
        normalized = _normalized_actor_id(candidate)
        if normalized is None or normalized in ordered_ids:
            continue
        ordered_ids.append(normalized)
    if not ordered_ids:
        return ()

    rows = connection.execute(
        select(
            teams_user_bindings.c.user_id,
            teams_user_bindings.c.teams_user_id,
        ).where(
            teams_user_bindings.c.company_id == company_id,
            or_(
                teams_user_bindings.c.user_id.in_(tuple(ordered_ids)),
                teams_user_bindings.c.teams_user_id.in_(tuple(ordered_ids)),
            ),
        )
    ).mappings().all()

    expanded_ids = list(ordered_ids)
    for row in rows:
        for candidate in (row.get("user_id"), row.get("teams_user_id")):
            normalized = _normalized_actor_id(candidate)
            if normalized is None or normalized in expanded_ids:
                continue
            expanded_ids.append(normalized)
    return tuple(expanded_ids)


def matches_auth_actor(auth_context: AuthContext, candidate: object) -> bool:
    """判断给定候选身份键是否属于当前认证上下文对应的同一人。"""

    normalized = _normalized_actor_id(candidate)
    if normalized is None:
        return False
    return normalized in resolve_auth_actor_ids(auth_context)


def matches_any_auth_actor(auth_context: AuthContext, candidates: Iterable[object]) -> bool:
    """判断候选集合里是否存在一个身份键命中当前同一人。"""

    actor_ids = set(resolve_auth_actor_ids(auth_context))
    return any(
        normalized in actor_ids
        for normalized in (_normalized_actor_id(candidate) for candidate in candidates)
        if normalized is not None
    )


def _normalized_actor_id(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
