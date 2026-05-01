"""Teams 绑定诊断页专用的只读查询。"""

from __future__ import annotations

from sqlalchemy import Select, select
from sqlalchemy.engine import Connection, RowMapping

from migrations.schema import team_sync_runs, teams_user_bindings, user_company_access, users


def list_team_binding_members(
    *,
    connection: Connection,
    company_id: str,
) -> list[RowMapping]:
    """返回公司内所有访问关系视角的 Teams 绑定诊断原始行。

    中文注释：
    这里以 `user_company_access` 为主轴，是因为诊断页首先要回答“这个企业当前有哪些成员，
    其中哪些还没形成稳定 Teams 绑定”。因此查询必须保留“成员存在但没有 binding”
    的行，不能像普通 join 那样只看已经绑定成功的记录。
    """

    statement: Select[tuple[object, ...]] = (
        select(
            user_company_access.c.id.label("access_id"),
            user_company_access.c.company_id,
            user_company_access.c.user_id,
            user_company_access.c.role,
            users.c.email,
            users.c.name,
            teams_user_bindings.c.id.label("binding_id"),
            teams_user_bindings.c.teams_user_id,
            teams_user_bindings.c.teams_tenant_id,
            teams_user_bindings.c.teams_object_id,
            teams_user_bindings.c.teams_conversation_id,
            teams_user_bindings.c.teams_user_name,
            teams_user_bindings.c.conversation_reference,
            teams_user_bindings.c.binding_status,
            teams_user_bindings.c.matched_by,
            teams_user_bindings.c.created_at.label("binding_created_at"),
            teams_user_bindings.c.updated_at.label("binding_updated_at"),
        )
        .join(users, users.c.id == user_company_access.c.user_id)
        .outerjoin(
            teams_user_bindings,
            (teams_user_bindings.c.company_id == user_company_access.c.company_id)
            & (teams_user_bindings.c.user_id == user_company_access.c.user_id),
        )
        .where(user_company_access.c.company_id == company_id)
        .order_by(users.c.email.asc(), user_company_access.c.id.asc())
    )
    return list(connection.execute(statement).mappings().all())


def list_orphan_team_bindings(
    *,
    connection: Connection,
    company_id: str,
) -> list[RowMapping]:
    """返回当前公司里找不到访问关系的孤儿 Teams 绑定。

    中文注释：
    `teams_user_bindings` 直接关联 `users`，而不是直接外键到 `user_company_access`。
    一旦历史数据删除或同步链路异常，就可能出现“binding 还在，但成员关系已经没了”
    的 orphan 记录。诊断页需要把这种高风险状态显式亮出来，避免管理员误以为
    账号仍然可用或绑定仍然健康。
    """

    statement: Select[tuple[object, ...]] = (
        select(
            teams_user_bindings.c.id.label("binding_id"),
            teams_user_bindings.c.company_id,
            teams_user_bindings.c.user_id,
            users.c.email,
            users.c.name,
            teams_user_bindings.c.teams_user_id,
            teams_user_bindings.c.teams_tenant_id,
            teams_user_bindings.c.teams_object_id,
            teams_user_bindings.c.teams_conversation_id,
            teams_user_bindings.c.teams_user_name,
            teams_user_bindings.c.conversation_reference,
            teams_user_bindings.c.binding_status,
            teams_user_bindings.c.matched_by,
            teams_user_bindings.c.created_at.label("binding_created_at"),
            teams_user_bindings.c.updated_at.label("binding_updated_at"),
        )
        .select_from(
            teams_user_bindings.join(users, users.c.id == teams_user_bindings.c.user_id).outerjoin(
                user_company_access,
                (user_company_access.c.company_id == teams_user_bindings.c.company_id)
                & (user_company_access.c.user_id == teams_user_bindings.c.user_id),
            )
        )
        .where(
            teams_user_bindings.c.company_id == company_id,
            user_company_access.c.id.is_(None),
        )
        .order_by(teams_user_bindings.c.updated_at.desc(), users.c.email.asc())
    )
    return list(connection.execute(statement).mappings().all())


def load_latest_team_sync_run(
    *,
    connection: Connection,
    company_id: str,
) -> RowMapping | None:
    """返回当前企业最近一次 Teams 同步运行摘要。"""

    statement: Select[tuple[object, ...]] = (
        select(team_sync_runs)
        .where(team_sync_runs.c.company_id == company_id)
        .order_by(team_sync_runs.c.started_at.desc(), team_sync_runs.c.id.desc())
    )
    return connection.execute(statement).mappings().first()
