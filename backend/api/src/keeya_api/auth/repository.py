"""鉴权持久化访问辅助函数。

本模块只封装鉴权相关表的单次读写操作，不承担状态机或权限判断。
service 层负责事务内调用顺序和业务规则，这里只提供清晰、可复用的
数据库访问原语。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy import Select, or_, select
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.auth.tokens import build_teams_binding_source_id
from keeya_api.infra.database import get_engine
from keeya_domain import RequestSource
from migrations.schema import (
    audit_logs,
    auth_login_challenges,
    companies,
    company_accounting_profiles,
    company_activation_invitations,
    sessions,
    teams_user_bindings,
    user_company_access,
    users,
)


def load_session(session_id: str) -> RowMapping | None:
    """在独立事务中按主键读取一条 session 记录。"""

    engine = get_engine()
    with engine.begin() as connection:
        return load_session_in_connection(connection=connection, session_id=session_id)


def load_session_in_connection(
    *,
    connection: Connection,
    session_id: str,
) -> RowMapping | None:
    """在现有事务内按主键读取一条 session 记录。"""

    statement: Select[tuple[object, ...]] = select(sessions).where(sessions.c.id == session_id)
    return connection.execute(statement).mappings().one_or_none()


def load_user_company_access(company_id: str, user_id: str) -> RowMapping | None:
    """使用独立连接读取一条 user_company_access 记录。"""

    engine = get_engine()
    with engine.begin() as connection:
        return load_user_company_access_in_connection(
            connection=connection,
            company_id=company_id,
            user_id=user_id,
        )


def load_user_company_access_in_connection(
    *,
    connection: Connection,
    company_id: str,
    user_id: str,
) -> RowMapping | None:
    """在现有事务内读取一条 user_company_access 记录。"""

    statement: Select[tuple[object, ...]] = select(user_company_access).where(
        user_company_access.c.company_id == company_id,
        user_company_access.c.user_id == user_id,
    )
    return connection.execute(statement).mappings().one_or_none()


def find_user_by_email(company_id: str, email: str) -> RowMapping | None:
    """在指定公司的访问关系范围内按邮箱查找用户。"""

    engine = get_engine()
    with engine.begin() as connection:
        statement: Select[tuple[object, ...]] = (
            select(users)
            .join(user_company_access, user_company_access.c.user_id == users.c.id)
            .where(
                user_company_access.c.company_id == company_id,
                users.c.email == email,
            )
        )
        return connection.execute(statement).mappings().one_or_none()


def find_user_by_email_global(
    *,
    connection: Connection,
    email: str,
) -> RowMapping | None:
    """按邮箱查找用户，不限制所属公司。"""

    statement: Select[tuple[object, ...]] = select(users).where(users.c.email == email)
    return connection.execute(statement).mappings().one_or_none()


def find_user_by_id(
    *,
    connection: Connection,
    user_id: str,
) -> RowMapping | None:
    """按用户 ID 读取一条 user 记录。"""

    statement: Select[tuple[object, ...]] = select(users).where(users.c.id == user_id)
    return connection.execute(statement).mappings().one_or_none()


def find_binding_by_tid_oid(
    company_id: str,
    teams_tenant_id: str,
    teams_object_id: str,
) -> RowMapping | None:
    """按稳定的 tenant/object 标识对查找 Teams 绑定。"""

    engine = get_engine()
    with engine.begin() as connection:
        binding_id = build_teams_binding_source_id(
            teams_tenant_id=teams_tenant_id,
            teams_object_id=teams_object_id,
        )
        identity_clause = (
            or_(
                teams_user_bindings.c.binding_id == binding_id,
                (teams_user_bindings.c.teams_tenant_id == teams_tenant_id)
                & (teams_user_bindings.c.teams_object_id == teams_object_id),
            )
            if binding_id is not None
            else (
                (teams_user_bindings.c.teams_tenant_id == teams_tenant_id)
                & (teams_user_bindings.c.teams_object_id == teams_object_id)
            )
        )
        statement: Select[tuple[object, ...]] = select(teams_user_bindings).where(
            teams_user_bindings.c.company_id == company_id,
            identity_clause,
        )
        return connection.execute(statement).mappings().one_or_none()


def find_binding_by_teams_user_id(
    company_id: str,
    teams_user_id: str,
) -> RowMapping | None:
    """在公司范围内按 Teams user id 查找绑定记录。"""

    engine = get_engine()
    with engine.begin() as connection:
        statement: Select[tuple[object, ...]] = select(teams_user_bindings).where(
            teams_user_bindings.c.company_id == company_id,
            teams_user_bindings.c.teams_user_id == teams_user_id,
        )
        return connection.execute(statement).mappings().one_or_none()


def find_binding_by_tid_oid_global(
    *,
    teams_tenant_id: str,
    teams_object_id: str,
) -> RowMapping | None:
    """跨公司按稳定的 tenant/object 标识查找 Teams 绑定。

    当前产品约束里，一个 Teams 组织只映射到一个 Keeya company；这里按
    `updated_at desc` 取最新一条记录，是为了兼容历史脏数据或重复补绑时
    的平滑读路径，避免 webhook 因 `one_or_none()` 命中多行直接报错。
    """

    engine = get_engine()
    with engine.begin() as connection:
        binding_id = build_teams_binding_source_id(
            teams_tenant_id=teams_tenant_id,
            teams_object_id=teams_object_id,
        )
        identity_clause = (
            or_(
                teams_user_bindings.c.binding_id == binding_id,
                (teams_user_bindings.c.teams_tenant_id == teams_tenant_id)
                & (teams_user_bindings.c.teams_object_id == teams_object_id),
            )
            if binding_id is not None
            else (
                (teams_user_bindings.c.teams_tenant_id == teams_tenant_id)
                & (teams_user_bindings.c.teams_object_id == teams_object_id)
            )
        )
        statement: Select[tuple[object, ...]] = (
            select(teams_user_bindings)
            .where(identity_clause)
            .order_by(
                teams_user_bindings.c.updated_at.desc(),
                teams_user_bindings.c.created_at.desc(),
            )
        )
        return connection.execute(statement).mappings().first()


def find_binding_by_teams_user_id_global(
    *,
    teams_user_id: str,
) -> RowMapping | None:
    """跨公司按 Teams user id 查找绑定记录。

    Bot webhook 首次收到活动时未必知道 company_id，只能先从已经存在的
    绑定反查租户边界。这里同样只返回最新一条，避免重复历史记录把整条
    Bot 接收链路打成 500。
    """

    engine = get_engine()
    with engine.begin() as connection:
        statement: Select[tuple[object, ...]] = (
            select(teams_user_bindings)
            .where(teams_user_bindings.c.teams_user_id == teams_user_id)
            .order_by(
                teams_user_bindings.c.updated_at.desc(),
                teams_user_bindings.c.created_at.desc(),
            )
        )
        return connection.execute(statement).mappings().first()


def upsert_teams_binding(binding: Mapping[str, object]) -> None:
    """插入或更新一条 Teams 绑定记录。

    `conversation_reference` 会被规范为 JSON 结构，避免直接把非 JSON 可序列化
    对象写入数据库字段。
    """

    engine = get_engine()
    now = datetime.now(UTC)
    with engine.begin() as connection:
        match_clause = teams_user_bindings.c.teams_user_id == binding["teams_user_id"]
        binding_source_id = binding.get("binding_id")
        if isinstance(binding_source_id, str) and binding_source_id.strip():
            match_clause = or_(
                teams_user_bindings.c.teams_user_id == binding["teams_user_id"],
                teams_user_bindings.c.binding_id == binding_source_id.strip(),
            )
        existing = connection.execute(
            select(teams_user_bindings).where(
                teams_user_bindings.c.company_id == binding["company_id"],
                match_clause,
            )
        ).mappings().one_or_none()
        payload = dict(binding)
        payload["updated_at"] = now
        if payload.get("conversation_reference") is not None:
            payload["conversation_reference"] = json.loads(
                json.dumps(payload["conversation_reference"])
            )
        if existing is None:
            payload.setdefault("created_at", now)
            connection.execute(teams_user_bindings.insert().values(**payload))
            return
        connection.execute(
            teams_user_bindings.update()
            .where(teams_user_bindings.c.id == existing["id"])
            .values(**payload)
        )


def find_active_invitation_by_email(
    *,
    connection: Connection,
    email: str,
    active_statuses: tuple[str, ...],
) -> RowMapping | None:
    """查找目标邮箱最近一条仍处于活跃状态的 invitation。"""

    statement: Select[tuple[object, ...]] = (
        select(company_activation_invitations)
        .where(
            company_activation_invitations.c.target_email == email,
            company_activation_invitations.c.status.in_(active_statuses),
        )
        .order_by(company_activation_invitations.c.created_at.desc())
    )
    return connection.execute(statement).mappings().first()


def find_invitation_by_code(
    *,
    connection: Connection,
    invite_code_digest: str,
) -> RowMapping | None:
    """按邀请码摘要查找仍可用于激活流程的 invitation 记录。"""

    statement: Select[tuple[object, ...]] = select(company_activation_invitations).where(
        company_activation_invitations.c.invite_code_digest == invite_code_digest
    )
    return connection.execute(statement).mappings().one_or_none()


def find_invitation_by_id(
    *,
    connection: Connection,
    invitation_id: str,
) -> RowMapping | None:
    """按 invitation 稳定业务主键查找记录。"""

    statement: Select[tuple[object, ...]] = select(company_activation_invitations).where(
        company_activation_invitations.c.id == invitation_id
    )
    return connection.execute(statement).mappings().one_or_none()


def create_company_shell(
    *,
    connection: Connection,
    company_id: str,
    company_name: str,
) -> None:
    """创建激活后所需的最小 company 主记录。

    `companies` 已经吸收原 `settings` 的 workspace 级字段，
    因此首次激活时不再需要额外创建 1:1 settings 壳表。这里故意只插入
    company 主记录，其余字段依赖默认值或后续显式 update，确保租户初始化
    的真相源只有一张表。
    """

    connection.execute(companies.insert().values(id=company_id, name=company_name))


def upsert_company_accounting_profile(
    *,
    connection: Connection,
    company_id: str,
    industry_type: str,
    updated_at: datetime,
) -> None:
    """创建或刷新与 company 配套的会计画像记录。

    企业初始化不是只创建 companies：分类、报表和期间计算会从
    company_accounting_profiles 读取企业会计画像。激活事务内必须同步写入
    该 profile，避免新激活公司进入工作台后下游能力读不到行业/报表上下文。
    """

    existing = connection.execute(
        select(company_accounting_profiles).where(
            company_accounting_profiles.c.company_id == company_id
        )
    ).mappings().one_or_none()
    values = {
        "industry_type": industry_type,
        "is_active": True,
        "updated_at": updated_at,
    }
    if existing is None:
        connection.execute(
            company_accounting_profiles.insert().values(
                company_id=company_id,
                **values,
            )
        )
        return
    connection.execute(
        company_accounting_profiles.update()
        .where(company_accounting_profiles.c.company_id == company_id)
        .values(**values)
    )


def create_invitation(
    *,
    connection: Connection,
    payload: Mapping[str, object],
) -> None:
    """插入一条新的 invitation 记录。"""

    connection.execute(company_activation_invitations.insert().values(**payload))


def update_invitation(
    *,
    connection: Connection,
    invitation_id: str,
    values: Mapping[str, object],
) -> None:
    """按主键更新 invitation 记录。"""

    connection.execute(
        company_activation_invitations.update()
        .where(company_activation_invitations.c.id == invitation_id)
        .values(**values)
    )


def create_or_update_user(
    *,
    connection: Connection,
    user_id: str,
    email: str,
    name: str | None = None,
    last_login_at: datetime | None = None,
    is_active: bool | None = True,
) -> None:
    """创建用户，或刷新已有用户记录上的账号快照字段。

    中文注释：
    `users` 现在只承载 PRD 6.7.1 里的身份与账号状态字段，因此这里除了邮箱外还会维护：
    1. `name`，供 `/auth/context` 与设置页直接展示；
    2. `last_login_at`，供后续审计/停用判断复用；
    3. `is_active`，确保显式停用后的账号不会在后续登录查找中继续命中。
    角色真相已经完全收敛到 `user_company_access.role`，这里不能再回写用户主表。
    """

    existing = find_user_by_email_global(connection=connection, email=email)
    if existing is None:
        insert_values: dict[str, object] = {"id": user_id, "email": email}
        if name is not None:
            insert_values["name"] = name
        if last_login_at is not None:
            insert_values["last_login_at"] = last_login_at
        if is_active is not None:
            insert_values["is_active"] = is_active
        connection.execute(users.insert().values(**insert_values))
        return
    values: dict[str, object] = {"email": email}
    if name is not None:
        values["name"] = name
    if last_login_at is not None:
        values["last_login_at"] = last_login_at
    if is_active is not None:
        values["is_active"] = is_active
    connection.execute(users.update().where(users.c.id == existing["id"]).values(**values))


def find_primary_user_company_access_for_user(
    *,
    connection: Connection,
    user_id: str,
) -> RowMapping | None:
    """返回用户最早的一条公司访问记录，作为其主公司绑定。"""

    statement: Select[tuple[object, ...]] = (
        select(user_company_access)
        .where(user_company_access.c.user_id == user_id)
        .order_by(user_company_access.c.granted_at.asc(), user_company_access.c.id.asc())
    )
    return connection.execute(statement).mappings().first()


def upsert_user_company_access(
    *,
    connection: Connection,
    access_id: str,
    company_id: str,
    user_id: str,
    role: str,
    invited_by: str | None = None,
    granted_at: datetime | None = None,
) -> None:
    """在公司范围内插入或更新用户访问关系。

    中文注释：
    执行层鉴权、角色展示和后续派生能力都必须以 `user_company_access` 为准。
    这里故意不再同步 `users.role`，避免重新引入第二份角色真相源。
    """

    existing = load_user_company_access_in_connection(
        connection=connection,
        company_id=company_id,
        user_id=user_id,
    )
    payload = {
        "company_id": company_id,
        "user_id": user_id,
        "role": role,
    }
    if invited_by is not None:
        payload["invited_by"] = invited_by
    if existing is None:
        if granted_at is not None:
            payload["granted_at"] = granted_at
        connection.execute(user_company_access.insert().values(id=access_id, **payload))
    else:
        connection.execute(
            user_company_access.update()
            .where(user_company_access.c.id == existing["id"])
            .values(**payload)
        )


def touch_user_last_login(
    *,
    connection: Connection,
    user_id: str,
    last_login_at: datetime,
) -> None:
    """回填用户最近登录时间。

    中文注释：
    登录成功时间必须写到 `users.last_login_at`，而不是只留在 session/audit 里。
    这样后续账号停用、活跃度审计和后台排障才能直接从用户主资料读取最近活跃时间。
    """

    connection.execute(
        users.update()
        .where(users.c.id == user_id)
        .values(last_login_at=last_login_at)
    )


def update_company_consent(
    *,
    connection: Connection,
    company_id: str,
    consent_agreed_at: datetime,
) -> None:
    """持久化公司同意授权协议的时间戳。"""

    connection.execute(
        companies.update()
        .where(companies.c.id == company_id)
        .values(consent_agreed_at=consent_agreed_at, updated_at=consent_agreed_at)
    )


def update_company_profile(
    *,
    connection: Connection,
    company_id: str,
    main_business_code: str,
    company_scale_code: str,
    default_locale: str,
    updated_at: datetime,
) -> None:
    """把激活页提交的公司 profile 字段写入 companies。

    这里更新的是“企业主数据 + workspace 级设置”的统一表。
    `company_accounting_profiles` 仍然只承载会计画像，因此不能把
    `main_business_code / company_scale_code / default_locale` 再拆到别的表里，
    否则设置页和激活链路又会回到双真相源。
    """

    connection.execute(
        companies.update()
        .where(companies.c.id == company_id)
        .values(
            main_business_code=main_business_code,
            company_scale_code=company_scale_code,
            default_locale=default_locale,
            updated_at=updated_at,
        )
    )


def create_session(
    *,
    connection: Connection,
    payload: Mapping[str, object],
) -> None:
    """插入一条新的 session 记录。"""

    connection.execute(sessions.insert().values(**payload))


def revoke_session(
    *,
    connection: Connection,
    session_id: str,
    revoked_at: datetime,
) -> None:
    """把目标 session 标记为在指定时间被撤销。"""

    connection.execute(
        sessions.update().where(sessions.c.id == session_id).values(revoked_at=revoked_at)
    )


def insert_audit_log(
    *,
    connection: Connection,
    company_id: str,
    actor_id: str,
    actor_role: str | None,
    action: str,
    object_type: str,
    object_id: str,
    request_source: RequestSource,
    reason: str | None = None,
) -> None:
    """插入一条鉴权相关的审计日志。"""

    connection.execute(
        audit_logs.insert().values(
            id=f"audit_{datetime.now(UTC).strftime('%Y%m%d%H%M%S%f')}",
            company_id=company_id,
            actor_id=actor_id,
            actor_role=actor_role,
            action=action,
            object_type=object_type,
            object_id=object_id,
            request_source=request_source.value,
            job_id=None,
            reason=reason,
            created_at=datetime.now(UTC),
        )
    )


def find_active_login_challenge(
    *,
    connection: Connection,
    company_id: str,
    email: str,
    challenge_type: str,
    status: str,
) -> RowMapping | None:
    """按邮箱与挑战类型查找最新的活跃登录挑战。"""

    statement: Select[tuple[object, ...]] = (
        select(auth_login_challenges)
        .where(
            auth_login_challenges.c.company_id == company_id,
            auth_login_challenges.c.email == email,
            auth_login_challenges.c.challenge_type == challenge_type,
            auth_login_challenges.c.status == status,
        )
        .order_by(auth_login_challenges.c.created_at.desc())
    )
    return connection.execute(statement).mappings().first()


def find_login_challenge_by_persisted_secret(
    *,
    connection: Connection,
    email: str,
    challenge_type: str,
    persisted_secret: str,
) -> RowMapping | None:
    """按数据库里保存的 challenge 密钥值查找登录挑战。

    该列在正式模式下保存摘要，在本地调试预览模式下可以保存明文验证码；
    repository 不判断模式，只按调用方给出的持久化值做等值查询。
    """

    statement: Select[tuple[object, ...]] = (
        select(auth_login_challenges)
        .where(
            auth_login_challenges.c.email == email,
            auth_login_challenges.c.challenge_type == challenge_type,
            auth_login_challenges.c.secret_hash == persisted_secret,
        )
        .order_by(auth_login_challenges.c.created_at.desc())
    )
    return connection.execute(statement).mappings().first()


def create_login_challenge(
    *,
    connection: Connection,
    payload: Mapping[str, object],
) -> None:
    """插入一条登录挑战记录。"""

    connection.execute(auth_login_challenges.insert().values(**payload))


def update_login_challenge(
    *,
    connection: Connection,
    challenge_id: str,
    values: Mapping[str, object],
) -> None:
    """按主键更新登录挑战记录。"""

    connection.execute(
        auth_login_challenges.update()
        .where(auth_login_challenges.c.id == challenge_id)
        .values(**values)
    )


def delete_login_challenge(
    *,
    connection: Connection,
    challenge_id: str,
) -> None:
    """按主键删除一条登录挑战记录。

    AI 编辑注释：验证码登录成功后的 challenge 已经完成一次性消费，
    service 层会先完成 session、last_login 与审计写入，再调用这里物理删除
    持有明文 secret 的记录；失败、过期和尝试耗尽路径仍保留状态记录用于排障。
    """

    connection.execute(
        auth_login_challenges.delete().where(auth_login_challenges.c.id == challenge_id)
    )


def find_session_by_id_for_update(
    *,
    connection: Connection,
    session_id: str,
) -> RowMapping | None:
    """在当前事务内读取一条供修改流程使用的 session 记录。"""

    statement: Select[tuple[object, ...]] = select(sessions).where(sessions.c.id == session_id)
    return connection.execute(statement).mappings().one_or_none()


def find_company_by_id(
    *,
    connection: Connection,
    company_id: str,
) -> RowMapping | None:
    """按公司 ID 查找 company shell 或已激活公司记录。"""

    statement: Select[tuple[object, ...]] = select(companies).where(companies.c.id == company_id)
    return connection.execute(statement).mappings().one_or_none()
