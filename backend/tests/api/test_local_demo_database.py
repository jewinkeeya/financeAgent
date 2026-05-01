"""本地 demo SQLite bootstrap 测试。

这个文件验证默认本地空 SQLite 在 API 启动前会被正确补齐 schema 与最小 auth 数据，
从而避免 `/login` 的登录挑战接口因为空库直接抛出 500。
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, inspect, select

from keeya_api.infra.local_demo_database import ensure_local_demo_database_ready
from migrations.schema import (
    auth_login_challenges,
    companies,
    sessions,
    teams_user_bindings,
    user_company_access,
    users,
)


def test_ensure_local_demo_database_ready_bootstraps_empty_default_sqlite(
    tmp_path: Path,
) -> None:
    """空默认 SQLite 应在首次启动时被补齐 schema 与最小 demo auth 数据。"""

    database_url = f"sqlite:///{tmp_path / 'keeya_demo.db'}"

    bootstrapped = ensure_local_demo_database_ready(
        env={},
        default_database_url=database_url,
    )

    assert bootstrapped is True

    engine = create_engine(database_url)
    try:
        table_names = set(inspect(engine).get_table_names())
        assert {
            "auth_login_challenges",
            "companies",
            "user_company_access",
            "sessions",
            "teams_user_bindings",
            "users",
        } <= table_names

        with engine.begin() as connection:
            company_row = connection.execute(
                select(companies).where(companies.c.id == "company_demo")
            ).mappings().one()
            user_rows = connection.execute(
                select(users).order_by(users.c.id.asc())
            ).mappings().all()
            access_rows = connection.execute(
                select(user_company_access).order_by(user_company_access.c.id.asc())
            ).mappings().all()
            session_rows = connection.execute(
                select(sessions).order_by(sessions.c.id.asc())
            ).mappings().all()
            binding_row = connection.execute(
                select(teams_user_bindings).where(
                    teams_user_bindings.c.id == "binding_company_demo_employee"
                )
            ).mappings().one()
            challenge_rows = connection.execute(select(auth_login_challenges)).mappings().all()

        assert company_row["name"] == "Keeya Demo Company"
        assert [row["email"] for row in user_rows] == [
            "manager@example.com",
            "employee@example.com",
            "finance@example.com",
            "owner@example.com",
        ]
        assert all("role" not in row for row in user_rows)
        assert [row["role"] for row in access_rows] == [
            "department_head",
            "employee",
            "finance",
            "owner",
        ]
        assert [row["id"] for row in session_rows] == [
            "share:report:reviewer-session",
            "web:desktop:department-head-session",
            "web:desktop:finance-session",
        ]
        assert binding_row["matched_by"] == "email"
        assert challenge_rows == []
    finally:
        engine.dispose()


def test_ensure_local_demo_database_ready_is_idempotent(tmp_path: Path) -> None:
    """已经 bootstrap 过的默认 SQLite 再次调用时不应重复写入 demo 数据。"""

    database_url = f"sqlite:///{tmp_path / 'keeya_demo.db'}"

    first_bootstrap = ensure_local_demo_database_ready(
        env={},
        default_database_url=database_url,
    )
    second_bootstrap = ensure_local_demo_database_ready(
        env={},
        default_database_url=database_url,
    )

    assert first_bootstrap is True
    assert second_bootstrap is False

    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            user_count = len(connection.execute(select(users)).mappings().all())
            access_count = len(connection.execute(select(user_company_access)).mappings().all())

        assert user_count == 4
        assert access_count == 4
    finally:
        engine.dispose()


def test_ensure_local_demo_database_ready_skips_explicit_database_url(
    tmp_path: Path,
) -> None:
    """显式数据库配置必须保持外部环境自主管理，不应被本地 demo bootstrap 接管。"""

    explicit_database_path = tmp_path / "explicit.db"
    bootstrapped = ensure_local_demo_database_ready(
        env={"KEEYA_DATABASE_URL": f"sqlite:///{explicit_database_path}"},
        default_database_url=f"sqlite:///{tmp_path / 'fallback.db'}",
    )

    assert bootstrapped is False
    assert explicit_database_path.exists() is False
