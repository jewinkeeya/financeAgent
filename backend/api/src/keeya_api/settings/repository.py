"""Persistence helpers for company and team settings."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from sqlalchemy import Select, or_, select
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import OperationalError, ProgrammingError

from migrations.schema import (
    companies,
    company_activation_invitations,
    company_teams_integrations,
    team_sync_runs,
    teams_user_bindings,
    user_company_access,
    users,
)

COMPANY_TEAMS_INTEGRATIONS_TABLE_NAME = "company_teams_integrations"


class MissingSettingsTableError(RuntimeError):
    """Raised when a required settings table has not been migrated yet."""

    def __init__(self, table_name: str) -> None:
        """Persist the missing table name for upstream fallback decisions."""

        super().__init__(f"required settings table is missing: {table_name}")
        self.table_name = table_name


def load_company_settings(
    *,
    connection: Connection,
    company_id: str,
) -> RowMapping | None:
    """Load company profile settings for one company."""

    # 设置页里展示的邀请码不属于当前登录用户，而是公司首次激活时
    # 绑定到该公司的那条 invitation 历史记录。这里直接从
    # `company_activation_invitations` 读取最近一条已激活记录的邀请码，
    # 避免前端再错误地拿 `company_id` 或会话态字段拼一个“邀请码”出来。
    latest_activation_invite_code = (
        select(company_activation_invitations.c.invite_code_digest)
        .where(
            company_activation_invitations.c.company_id == company_id,
            company_activation_invitations.c.status == "activated",
        )
        .order_by(
            company_activation_invitations.c.updated_at.desc(),
            company_activation_invitations.c.created_at.desc(),
        )
        .limit(1)
        .scalar_subquery()
    )
    statement: Select[tuple[object, ...]] = (
        select(
            companies.c.id.label("company_id"),
            companies.c.name.label("company_name"),
            companies.c.main_business_code,
            companies.c.company_scale_code,
            companies.c.default_locale,
            companies.c.consent_agreed_at,
            latest_activation_invite_code.label("activation_invite_code"),
            companies.c.updated_at,
        )
        .where(companies.c.id == company_id)
    )
    return connection.execute(statement).mappings().one_or_none()


def load_user(
    *,
    connection: Connection,
    user_id: str,
) -> RowMapping | None:
    """Load one user row by id."""

    return connection.execute(select(users).where(users.c.id == user_id)).mappings().one_or_none()


def update_company_settings(
    *,
    connection: Connection,
    company_id: str,
    company_name: str,
    main_business_code: str,
    company_scale_code: str,
    default_locale: str,
    updated_at: datetime,
) -> None:
    """Persist company profile settings without touching consent timestamp.

    设置页现在只更新 `companies`，因为企业基础资料和 workspace
    默认偏好已经收口到同一张表。这里刻意保留“不覆盖 consent”的边界，
    避免用户在设置页二次编辑资料时污染首次激活时产生的合规存证时间。
    """

    connection.execute(
        companies.update()
        .where(companies.c.id == company_id)
        .values(
            name=company_name,
            main_business_code=main_business_code,
            company_scale_code=company_scale_code,
            default_locale=default_locale,
            updated_at=updated_at,
        )
    )


def list_team_members(
    *,
    connection: Connection,
    company_id: str,
) -> list[RowMapping]:
    """List team members with optional Teams binding status."""

    statement: Select[tuple[object, ...]] = (
        select(
            user_company_access.c.id.label("member_id"),
            user_company_access.c.user_id,
            user_company_access.c.role,
            users.c.email,
            users.c.name,
            teams_user_bindings.c.binding_status,
            teams_user_bindings.c.teams_user_name,
        )
        .join(users, users.c.id == user_company_access.c.user_id)
        .outerjoin(
            teams_user_bindings,
            (teams_user_bindings.c.company_id == user_company_access.c.company_id)
            & (teams_user_bindings.c.user_id == user_company_access.c.user_id),
        )
        .where(user_company_access.c.company_id == company_id)
        .order_by(users.c.email.asc())
    )
    return list(connection.execute(statement).mappings().all())


def load_teams_integration(
    *,
    connection: Connection,
    company_id: str,
) -> RowMapping | None:
    """Load Teams integration metadata and encrypted secret for one company."""

    try:
        return (
            connection.execute(
                select(company_teams_integrations).where(
                    company_teams_integrations.c.company_id == company_id
                )
            )
            .mappings()
            .one_or_none()
        )
    except (OperationalError, ProgrammingError) as exc:
        _raise_missing_settings_table_if_needed(
            exc,
            table_name=COMPANY_TEAMS_INTEGRATIONS_TABLE_NAME,
        )
        raise


def upsert_teams_integration(
    *,
    connection: Connection,
    company_id: str,
    teams_tenant_id: str,
    client_id: str,
    secret_ciphertext: str,
    secret_last_four: str,
    now: datetime,
) -> None:
    """Insert or update Teams integration credentials for one company."""

    try:
        existing = load_teams_integration(connection=connection, company_id=company_id)
        payload = {
            "teams_tenant_id": teams_tenant_id,
            "client_id": client_id,
            "secret_ciphertext": secret_ciphertext,
            "secret_last_four": secret_last_four,
            "connection_status": "configured",
            "last_sync_error": None,
            "updated_at": now,
        }
        if existing is None:
            connection.execute(
                company_teams_integrations.insert().values(
                    company_id=company_id,
                    created_at=now,
                    **payload,
                )
            )
            return
        connection.execute(
            company_teams_integrations.update()
            .where(company_teams_integrations.c.company_id == company_id)
            .values(**payload)
        )
    except (OperationalError, ProgrammingError) as exc:
        _raise_missing_settings_table_if_needed(
            exc,
            table_name=COMPANY_TEAMS_INTEGRATIONS_TABLE_NAME,
        )
        raise


def update_teams_integration_sync_state(
    *,
    connection: Connection,
    company_id: str,
    connection_status: str,
    last_synced_at: datetime | None,
    last_sync_error: str | None,
    updated_at: datetime,
) -> None:
    """Persist the last Teams sync outcome for one company."""

    try:
        connection.execute(
            company_teams_integrations.update()
            .where(company_teams_integrations.c.company_id == company_id)
            .values(
                connection_status=connection_status,
                last_synced_at=last_synced_at,
                last_sync_error=last_sync_error,
                updated_at=updated_at,
            )
        )
    except (OperationalError, ProgrammingError) as exc:
        _raise_missing_settings_table_if_needed(
            exc,
            table_name=COMPANY_TEAMS_INTEGRATIONS_TABLE_NAME,
        )
        raise


def insert_team_sync_run(
    *,
    connection: Connection,
    payload: Mapping[str, object],
) -> None:
    """Insert one Teams sync run record."""

    connection.execute(team_sync_runs.insert().values(**payload))


def finish_team_sync_run(
    *,
    connection: Connection,
    run_id: str,
    values: Mapping[str, object],
) -> None:
    """Update one Teams sync run with its terminal outcome."""

    connection.execute(
        team_sync_runs.update().where(team_sync_runs.c.id == run_id).values(**values)
    )


def find_user_by_email(
    *,
    connection: Connection,
    email: str,
) -> RowMapping | None:
    """Find a globally unique user by normalized email."""

    return connection.execute(select(users).where(users.c.email == email)).mappings().one_or_none()


def _raise_missing_settings_table_if_needed(
    error: OperationalError | ProgrammingError,
    *,
    table_name: str,
) -> None:
    """Translate driver-specific missing-table errors into a stable domain exception."""

    # 老环境可能已经升级了 settings 页面代码，但数据库尚未跑到
    # `company_teams_integrations` 这张表所在版本。这里把 PostgreSQL 的
    # `relation does not exist` 与 SQLite 的 `no such table` 统一映射成仓库
    # 内部异常，交给 service 层决定是降级读取还是给出可执行的迁移提示。
    error_message = str(getattr(error, "orig", error)).lower()
    missing_table_markers = (
        "does not exist",
        "undefinedtable",
        "no such table",
    )
    if table_name.lower() in error_message and any(
        marker in error_message for marker in missing_table_markers
    ):
        raise MissingSettingsTableError(table_name) from error


def upsert_synced_user(
    *,
    connection: Connection,
    user_id: str,
    email: str,
    name: str,
) -> tuple[str, bool]:
    """Create or update a synced user and return whether it was newly inserted."""

    existing = find_user_by_email(connection=connection, email=email)
    if existing is None:
        connection.execute(
            users.insert().values(id=user_id, email=email, name=name, is_active=True)
        )
        return user_id, True
    connection.execute(
        users.update()
        .where(users.c.id == existing["id"])
        .values(
            name=name or existing["name"],
            is_active=True,
        )
    )
    return str(existing["id"]), False


def insert_manual_user(
    *,
    connection: Connection,
    user_id: str,
    email: str,
    name: str,
) -> str:
    """Create a user row for an administrator-entered company member."""

    # AI 编辑注释：手动添加成员只在用户不存在时创建全局 user。
    # 如果邮箱已经存在，service 层会复用既有 user_id，避免这里改写可能属于
    # 其他企业上下文的姓名等全局身份字段。
    connection.execute(
        users.insert().values(
            id=user_id,
            email=email,
            name=name,
            is_active=True,
        )
    )
    return user_id


def load_user_company_access_for_user(
    *,
    connection: Connection,
    company_id: str,
    user_id: str,
) -> RowMapping | None:
    """Find a company access row by company and user."""

    return (
        connection.execute(
            select(user_company_access).where(
                user_company_access.c.company_id == company_id,
                user_company_access.c.user_id == user_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def insert_manual_user_company_access(
    *,
    connection: Connection,
    access_id: str,
    company_id: str,
    user_id: str,
    role: str,
    invited_by: str,
    granted_at: datetime,
) -> None:
    """Insert the current company's access row for a manually added member."""

    # AI 编辑注释：成员补录的业务真相是 user_company_access。
    # 这里不写 teams_user_bindings，避免把人工录入误表达成 Teams 已绑定；
    # 列表层会因为缺少 binding row 自然显示 Pending，后续再由 Teams 补绑链路收口。
    connection.execute(
        user_company_access.insert().values(
            id=access_id,
            company_id=company_id,
            user_id=user_id,
            role=role,
            invited_by=invited_by,
            granted_at=granted_at,
        )
    )


def upsert_synced_user_company_access(
    *,
    connection: Connection,
    access_id: str,
    company_id: str,
    user_id: str,
    target_role: str,
    invited_by: str | None = None,
    granted_at: datetime | None = None,
) -> bool:
    """Create or update a synced company access role and return whether it was inserted."""

    existing = load_user_company_access_for_user(
        connection=connection,
        company_id=company_id,
        user_id=user_id,
    )
    if existing is not None:
        existing_role = str(existing["role"])
        # 中文注释：owner/finance 属于更高优先级的人工角色，不允许被 Teams
        # 目录同步自动覆盖；department_head 仅作为“目录里确认为他人 manager”
        # 的派生角色，在 employee <-> department_head 之间自动收敛。
        if existing_role in {"owner", "finance"}:
            return False
        if existing_role != target_role:
            connection.execute(
                user_company_access.update()
                .where(user_company_access.c.id == existing["id"])
                .values(role=target_role)
            )
        return False
    payload: dict[str, object] = {
        "id": access_id,
        "company_id": company_id,
        "user_id": user_id,
        "role": target_role,
    }
    if invited_by is not None:
        payload["invited_by"] = invited_by
    if granted_at is not None:
        payload["granted_at"] = granted_at
    connection.execute(user_company_access.insert().values(**payload))
    return True


def upsert_synced_teams_binding(
    *,
    connection: Connection,
    row_id: str,
    company_id: str,
    user_id: str,
    teams_user_id: str,
    binding_id: str | None,
    teams_tenant_id: str | None,
    teams_object_id: str | None,
    teams_user_name: str,
    teams_email: str | None,
    teams_user_principal_name: str | None,
    teams_department: str | None,
    teams_job_title: str | None,
    manager_binding_id: str | None,
    manager_teams_user_id: str | None,
    manager_name: str | None,
    manager_email: str | None,
    teams_photo_storage_key: str | None,
    teams_profile_synced_at: datetime,
    teams_account_enabled: bool | None,
    teams_office_location: str | None,
    teams_employee_id: str | None,
    updated_at: datetime,
) -> None:
    """Create or update the Teams binding produced by directory sync."""

    match_clause = teams_user_bindings.c.teams_user_id == teams_user_id
    if binding_id is not None:
        match_clause = or_(
            teams_user_bindings.c.teams_user_id == teams_user_id,
            teams_user_bindings.c.binding_id == binding_id,
        )
    existing = (
        connection.execute(
            select(teams_user_bindings).where(
                teams_user_bindings.c.company_id == company_id,
                match_clause,
            )
        )
        .mappings()
        .one_or_none()
    )
    payload = {
        "user_id": user_id,
        "binding_id": binding_id,
        "teams_tenant_id": teams_tenant_id,
        "teams_object_id": teams_object_id,
        "teams_user_name": teams_user_name,
        "teams_email": teams_email,
        "teams_user_principal_name": teams_user_principal_name,
        "teams_department": teams_department,
        "teams_job_title": teams_job_title,
        "manager_binding_id": manager_binding_id,
        "manager_teams_user_id": manager_teams_user_id,
        "manager_name": manager_name,
        "manager_email": manager_email,
        "teams_photo_storage_key": teams_photo_storage_key,
        "teams_profile_synced_at": teams_profile_synced_at,
        "teams_account_enabled": teams_account_enabled,
        "teams_office_location": teams_office_location,
        "teams_employee_id": teams_employee_id,
        "binding_status": "active",
        "matched_by": "teams_sync",
        "updated_at": updated_at,
    }
    if existing is None:
        connection.execute(
            teams_user_bindings.insert().values(
                id=row_id,
                company_id=company_id,
                teams_user_id=teams_user_id,
                created_at=updated_at,
                **payload,
            )
        )
        return
    connection.execute(
        teams_user_bindings.update()
        .where(teams_user_bindings.c.id == existing["id"])
        .values(**payload)
    )


def update_team_member(
    *,
    connection: Connection,
    company_id: str,
    member_id: str,
    binding_status: str | None,
    role: str | None,
) -> None:
    """Update optional company role and Teams binding status for one member.

    中文注释：
    `user_company_access.role` 是客户侧成员访问能力的持久真相源。普通成员编辑
    只允许写入 service 层校验过的四个客户侧 role；Teams binding 状态即使保留
    兼容参数，也继续被视为同步/诊断链路的字段，不能重新引入 permission package。
    """

    access_row = connection.execute(
        select(user_company_access).where(
            user_company_access.c.id == member_id,
            user_company_access.c.company_id == company_id,
        )
    ).mappings().one_or_none()
    if access_row is None:
        return
    if role is not None:
        connection.execute(
            user_company_access.update()
            .where(
                user_company_access.c.id == member_id,
                user_company_access.c.company_id == company_id,
            )
            .values(role=role)
        )
    if binding_status is None:
        return
    connection.execute(
        teams_user_bindings.update()
        .where(
            teams_user_bindings.c.company_id == company_id,
            teams_user_bindings.c.user_id == access_row["user_id"],
        )
        .values(binding_status=binding_status)
    )
