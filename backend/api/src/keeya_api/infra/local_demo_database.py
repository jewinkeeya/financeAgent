"""默认本地 demo SQLite bootstrap 辅助函数。

这个模块只处理“未显式配置数据库、且仍在使用仓库默认 SQLite 文件”的本地开发场景。
目标是保证 Web `/login` 这类依赖 auth 表的页面在空库启动时不会直接 500；
一旦用户显式提供 PostgreSQL/其他 SQLite 配置，就完全交还给外部 migration 流程。
"""

from __future__ import annotations

from collections.abc import Mapping
from os import environ

from sqlalchemy import create_engine, inspect, select
from sqlalchemy.engine import Engine

from keeya_api.infra.database import DEFAULT_DATABASE_URL
from keeya_api.infra.sql_debug_logging import attach_sql_debug_logging
from migrations.db_config import (
    EXPLICIT_DATABASE_URL_KEY,
    escape_configparser_value,
    resolve_database_url,
)
from migrations.schema import companies, sessions, teams_user_bindings, user_company_access, users

_LOCAL_DEMO_REQUIRED_TABLES = {
    "companies",
    "user_company_access",
    "sessions",
    "teams_user_bindings",
    "users",
}


def ensure_local_demo_database_ready(
    *,
    env: Mapping[str, str] | None = None,
    default_database_url: str = DEFAULT_DATABASE_URL,
) -> bool:
    """在默认本地 SQLite 缺少 auth schema 时自动补齐表结构与最小 demo 数据。

    Returns:
        ``True`` 表示本次执行了 bootstrap；``False`` 表示当前环境不需要或已经完成。
    """

    resolved_env = environ if env is None else env
    database_url = resolve_database_url(resolved_env, default_database_url)
    if not _should_bootstrap_local_demo_database(
        env=resolved_env,
        database_url=database_url,
        default_database_url=default_database_url,
    ):
        return False

    engine = _create_runtime_engine(database_url)
    try:
        existing_tables = set(inspect(engine).get_table_names())
    finally:
        engine.dispose()

    if _LOCAL_DEMO_REQUIRED_TABLES.issubset(existing_tables):
        return False

    # 这里优先尝试走 Alembic，把默认本地库升级到当前 revision；
    # 只有在开发依赖未安装时才退回 metadata.create_all，避免空库把 `/login`
    # 的第一次数据库访问直接炸成 “no such table: users”。
    _upgrade_local_demo_schema(database_url)
    _seed_local_demo_auth_rows(database_url)
    return True


def _should_bootstrap_local_demo_database(
    *,
    env: Mapping[str, str],
    database_url: str,
    default_database_url: str,
) -> bool:
    """判断当前进程是否仍处于允许自动 bootstrap 的默认本地 SQLite 场景。"""

    if env.get(EXPLICIT_DATABASE_URL_KEY):
        return False
    if database_url != default_database_url:
        return False
    return database_url.startswith("sqlite:///")


def _create_runtime_engine(database_url: str) -> Engine:
    """为 bootstrap 检查/写入创建独立 engine，避免污染 API 运行时的缓存连接。"""

    if database_url.startswith("sqlite"):
        # AI 编辑注释：本地 demo bootstrap 使用独立 engine，但仍属于运行时数据库访问。
        # 这里复用同一个 SQL debug attach，确保启动补库阶段也只打印实际 SQL 本体。
        return attach_sql_debug_logging(
            create_engine(
                database_url,
                future=True,
                connect_args={"check_same_thread": False},
            )
        )
    return attach_sql_debug_logging(create_engine(database_url, future=True))


def _upgrade_local_demo_schema(database_url: str) -> None:
    """把默认本地 SQLite 升级到当前 schema；缺少 Alembic 时退回 metadata.create_all。"""

    try:
        from alembic import command
        from alembic.config import Config
    except ImportError:
        from migrations.schema import metadata

        engine = _create_runtime_engine(database_url)
        try:
            metadata.create_all(engine)
        finally:
            engine.dispose()
        return

    from pathlib import Path

    backend_root = Path(__file__).resolve().parents[4]
    alembic_config = Config(str(backend_root / "alembic.ini"))
    alembic_config.set_main_option(
        "sqlalchemy.url",
        escape_configparser_value(database_url),
    )
    alembic_config.set_main_option(
        "script_location",
        str(backend_root / "migrations"),
    )
    # 仓库当前 migration 图上存在并行 head；本地 bootstrap 需要一次性追到全部 heads，
    # 否则 Alembic 会因为 `head` 歧义直接中断，空库仍旧无法承接 `/login` 的 auth 查询。
    command.upgrade(alembic_config, "heads")
    _fallback_to_metadata_create_all_if_schema_incomplete(database_url)


def _fallback_to_metadata_create_all_if_schema_incomplete(database_url: str) -> None:
    """当 Alembic 没把本地空库补完整时，退回 metadata.create_all 兜底。

    中文注释：
    默认 demo SQLite 的目标是“保证本地开发可以启动并验证 auth/settings 链路”，
    不是演练完整生产迁移图。仓库当前 Alembic 图存在多 head 与历史修复迁移并存，
    个别环境下 `upgrade heads` 可能只把版本表推进到最新 revision，但并没有真的
    创建齐基础 auth 表。这里在 upgrade 后做一次表完整性校验；若仍缺关键表，
    再退回 `metadata.create_all`，确保开发机不会因为空库直接卡死在 `/login`。
    """

    engine = _create_runtime_engine(database_url)
    try:
        existing_tables = set(inspect(engine).get_table_names())
        if _LOCAL_DEMO_REQUIRED_TABLES.issubset(existing_tables):
            return
        from migrations.schema import metadata

        metadata.create_all(engine)
    finally:
        engine.dispose()


def _seed_local_demo_auth_rows(database_url: str) -> None:
    """仅在 brand-new 默认本地库里写入最小 auth demo 数据。

    这里故意只补公司、成员、session 与 Teams 绑定四类最小数据：
    - `/login` 发验证码时需要 `users + user_company_access`
    - 本地免密和文档示例会读取 `sessions`
    - Teams 绑定回归依赖 `teams_user_bindings`
    若库里已经有任何 company/user 数据，则说明操作者正在维护自己的本地数据，
    bootstrap 必须立刻停手，不能把 demo company 混进已有环境。
    """

    engine = _create_runtime_engine(database_url)
    try:
        with engine.begin() as connection:
            existing_company = connection.execute(
                select(companies.c.id).limit(1)
            ).first()
            existing_user = connection.execute(select(users.c.id).limit(1)).first()
            if existing_company is not None or existing_user is not None:
                return

            connection.execute(
                companies.insert().values(
                    id="company_demo",
                    name="Keeya Demo Company",
                    country_code="FR",
                )
            )
            connection.execute(
                users.insert(),
                [
                    {
                        "id": "user_owner_1",
                        "email": "owner@example.com",
                        "name": "Owner One",
                    },
                    {
                        "id": "user_department_head_1",
                        "email": "manager@example.com",
                        "name": "Manager One",
                    },
                    {
                        "id": "user_finance_1",
                        "email": "finance@example.com",
                        "name": "Finance One",
                    },
                    {
                        "id": "user_employee_1",
                        "email": "employee@example.com",
                        "name": "Employee One",
                    },
                ],
            )
            connection.execute(
                user_company_access.insert(),
                [
                    {
                        "id": "access_owner_1",
                        "company_id": "company_demo",
                        "user_id": "user_owner_1",
                        "role": "owner",
                    },
                    {
                        "id": "access_finance_1",
                        "company_id": "company_demo",
                        "user_id": "user_finance_1",
                        "role": "finance",
                    },
                    {
                        "id": "access_department_head_1",
                        "company_id": "company_demo",
                        "user_id": "user_department_head_1",
                        "role": "department_head",
                    },
                    {
                        "id": "access_employee_1",
                        "company_id": "company_demo",
                        "user_id": "user_employee_1",
                        "role": "employee",
                    },
                ],
            )
            connection.execute(
                sessions.insert(),
                [
                    {
                        "id": "web:desktop:department-head-session",
                        "company_id": "company_demo",
                        "actor_id": "user_department_head_1",
                        "actor_type": "user",
                        "channel": "desktop",
                    },
                    {
                        "id": "web:desktop:finance-session",
                        "company_id": "company_demo",
                        "actor_id": "user_finance_1",
                        "actor_type": "user",
                        "channel": "desktop",
                    },
                    {
                        "id": "share:report:reviewer-session",
                        "company_id": "company_demo",
                        "actor_id": "reviewer@example.com",
                        "actor_type": "reviewer",
                        "channel": "share",
                    },
                ],
            )
            connection.execute(
                teams_user_bindings.insert().values(
                    id="binding_company_demo_employee",
                    company_id="company_demo",
                    user_id="user_employee_1",
                    teams_user_id="teams-user-1",
                    teams_tenant_id=None,
                    teams_object_id=None,
                    teams_conversation_id="conversation-1",
                    teams_user_name="Employee One",
                    conversation_reference={
                        "service_url": "https://service.example.com",
                        "conversation_id": "conversation-1",
                        "bot_id": "bot-1",
                    },
                    binding_status="temporary_email_match",
                    matched_by="email",
                )
            )
    finally:
        engine.dispose()
