from __future__ import annotations

import importlib
from pathlib import Path
from unittest.mock import MagicMock, patch

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_CONFIG_PATH = REPO_ROOT / "alembic.ini"
AUTH_REAL_FLOW_MIGRATION = importlib.import_module(
    "migrations.versions.20260414_0008_auth_real_flow"
)
AUTH_SETTINGS_TEAMS_MIGRATION = importlib.import_module(
    "migrations.versions.20260415_0009_auth_settings_teams"
)
AUTH_TEAMS_BINDING_PROFILE_MIGRATION = importlib.import_module(
    "migrations.versions.20260418_0021_expand_teams_user_bindings_profile"
)


def _build_alembic_config(database_url: str) -> Config:
    config = Config(str(ALEMBIC_CONFIG_PATH))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_auth_real_flow_upgrade_repairs_legacy_users_user_id_column() -> None:
    """
    测试说明：
    测试场景标识：
    test_auth_real_flow_upgrade_repairs_legacy_users_user_id_column
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    op_mock = MagicMock()
    bind = MagicMock()
    bind.dialect.name = "postgresql"
    op_mock.get_bind.return_value = bind
    inspector = MagicMock()
    inspector.get_columns.return_value = [
        {"name": "user_id"},
        {"name": "email"},
        {"name": "created_at"},
    ]

    with (
        patch.object(AUTH_REAL_FLOW_MIGRATION, "op", op_mock),
        patch.object(AUTH_REAL_FLOW_MIGRATION.sa, "inspect", return_value=inspector),
    ):
        AUTH_REAL_FLOW_MIGRATION._repair_legacy_users_primary_key_column()

    op_mock.alter_column.assert_called_once_with("users", "user_id", new_column_name="id")


def test_auth_settings_teams_upgrade_uses_direct_add_column_for_postgresql_users() -> None:
    """
    测试说明：
    测试场景标识：
    test_auth_settings_teams_upgrade_uses_direct_add_column_for_postgresql_users
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    op_mock = MagicMock()
    bind = MagicMock()
    bind.dialect.name = "postgresql"
    op_mock.get_bind.return_value = bind
    inspector = MagicMock()
    inspector.get_columns.return_value = [
        {"name": "id"},
        {"name": "email"},
    ]

    with (
        patch.object(AUTH_SETTINGS_TEAMS_MIGRATION, "op", op_mock),
        patch.object(AUTH_SETTINGS_TEAMS_MIGRATION.sa, "inspect", return_value=inspector),
    ):
        AUTH_SETTINGS_TEAMS_MIGRATION._ensure_users_display_name_column()

    op_mock.add_column.assert_called_once()
    call_args = op_mock.add_column.call_args
    assert call_args.args[0] == "users"
    assert call_args.args[1].name == "display_name"


def test_auth_settings_teams_upgrade_skips_display_name_when_column_already_exists() -> None:
    """
    测试说明：
    测试场景标识：
    test_auth_settings_teams_upgrade_skips_display_name_when_column_already_exists
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    op_mock = MagicMock()
    bind = MagicMock()
    bind.dialect.name = "postgresql"
    op_mock.get_bind.return_value = bind
    inspector = MagicMock()
    inspector.get_columns.return_value = [
        {"name": "id"},
        {"name": "email"},
        {"name": "display_name"},
    ]

    with (
        patch.object(AUTH_SETTINGS_TEAMS_MIGRATION, "op", op_mock),
        patch.object(AUTH_SETTINGS_TEAMS_MIGRATION.sa, "inspect", return_value=inspector),
    ):
        AUTH_SETTINGS_TEAMS_MIGRATION._ensure_users_display_name_column()

    op_mock.add_column.assert_not_called()


def test_teams_binding_profile_upgrade_uses_direct_add_column_for_postgresql() -> None:
    """
    测试说明：
    测试场景标识：
    test_teams_binding_profile_upgrade_uses_direct_add_column_for_postgresql
    新增 Teams 画像字段时，PostgreSQL 应优先走直接 `ADD COLUMN`，
    避免在已有外键/唯一约束的绑定表上不必要地重建整表。
    """

    op_mock = MagicMock()
    bind = MagicMock()
    bind.dialect.name = "postgresql"
    op_mock.get_bind.return_value = bind
    inspector = MagicMock()
    inspector.has_table.return_value = True
    inspector.get_columns.return_value = [
        {"name": "id"},
        {"name": "company_id"},
        {"name": "user_id"},
        {"name": "teams_user_id"},
    ]

    with (
        patch.object(AUTH_TEAMS_BINDING_PROFILE_MIGRATION, "op", op_mock),
        patch.object(
            AUTH_TEAMS_BINDING_PROFILE_MIGRATION.sa,
            "inspect",
            return_value=inspector,
        ),
    ):
        AUTH_TEAMS_BINDING_PROFILE_MIGRATION._ensure_teams_user_bindings_profile_columns()

    added_column_names = [call.args[1].name for call in op_mock.add_column.call_args_list]
    assert "binding_id" in added_column_names
    assert "manager_email" in added_column_names
    assert "teams_employee_id" in added_column_names


def test_teams_binding_profile_upgrade_creates_partial_binding_index_when_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_teams_binding_profile_upgrade_creates_partial_binding_index_when_missing
    `binding_id` 允许在临时邮箱补绑阶段为空，因此 migration 必须创建“非空时唯一”
    的部分索引，而不是普通 unique constraint。
    """

    op_mock = MagicMock()
    bind = MagicMock()
    bind.dialect.name = "sqlite"
    op_mock.get_bind.return_value = bind
    inspector = MagicMock()
    inspector.has_table.return_value = True
    inspector.get_indexes.return_value = []

    with (
        patch.object(AUTH_TEAMS_BINDING_PROFILE_MIGRATION, "op", op_mock),
        patch.object(
            AUTH_TEAMS_BINDING_PROFILE_MIGRATION.sa,
            "inspect",
            return_value=inspector,
        ),
    ):
        AUTH_TEAMS_BINDING_PROFILE_MIGRATION._ensure_teams_user_bindings_binding_index()

    op_mock.create_index.assert_called_once()
    _, table_name, columns = op_mock.create_index.call_args.args[:3]
    assert table_name == "teams_user_bindings"
    assert columns == ["company_id", "binding_id"]
    assert op_mock.create_index.call_args.kwargs["unique"] is True


def test_wave_a_auth_migration_adds_auth_real_flow_columns_and_tables(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_wave_a_auth_migration_adds_auth_real_flow_columns_and_tables
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'auth_migration.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "heads")

    engine = create_engine(database_url)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    session_columns = {column["name"] for column in inspector.get_columns("sessions")}
    teams_binding_columns = {
        column["name"] for column in inspector.get_columns("teams_user_bindings")
    }
    teams_binding_indexes = {
        index["name"] for index in inspector.get_indexes("teams_user_bindings")
    }
    activation_invitation_columns = {
        column["name"]
        for column in inspector.get_columns("company_activation_invitations")
    }
    login_challenge_columns = {
        column["name"] for column in inspector.get_columns("auth_login_challenges")
    }
    activation_invitation_indexes = {
        index["name"]
        for index in inspector.get_indexes("company_activation_invitations")
    }
    activation_invitation_checks = [
        (check.get("sqltext") or "")
        for check in inspector.get_check_constraints("company_activation_invitations")
    ]
    login_challenge_indexes = {
        index["name"] for index in inspector.get_indexes("auth_login_challenges")
    }
    engine.dispose()

    assert {"actor_type", "share_scope", "revoked_at"}.issubset(session_columns)
    assert {
        "binding_id",
        "teams_object_id",
        "teams_conversation_id",
        "teams_user_name",
        "teams_email",
        "teams_user_principal_name",
        "teams_department",
        "teams_job_title",
        "manager_binding_id",
        "manager_teams_user_id",
        "manager_name",
        "manager_email",
        "teams_photo_storage_key",
        "teams_profile_synced_at",
        "teams_account_enabled",
        "teams_office_location",
        "teams_employee_id",
        "conversation_reference",
        "binding_status",
        "matched_by",
    }.issubset(teams_binding_columns)
    assert (
        "ux_teams_user_bindings_company_binding_id_not_null"
        in teams_binding_indexes
    )
    assert "company_activation_invitations" in tables
    assert "company_invitations" not in tables
    assert {
        "id",
        "company_id",
        "target_email",
        "invite_code_digest",
        "delivery_mode",
        "status",
        "expires_at",
        "sent_at",
        "last_delivery_error",
        "created_at",
        "updated_at",
    }.issubset(activation_invitation_columns)
    assert not {
        "invite_code_hash",
        "magic_link_nonce",
        "magic_link_token_version",
        "status_reason",
        "consumed_at",
        "activated_at",
        "activated_company_id",
        "activated_by_user_id",
        "superseded_by_invitation_id",
    }.intersection(activation_invitation_columns)
    assert {
        "id",
        "company_id",
        "user_id",
        "email",
        "challenge_type",
        "secret_hash",
        "status",
        "expires_at",
        "consumed_at",
        "attempt_count",
        "max_attempts",
        "delivery_count",
        "last_sent_at",
        "superseded_by_challenge_id",
        "created_at",
    }.issubset(login_challenge_columns)
    assert (
        "ux_company_activation_invitations_active_target_email"
        in activation_invitation_indexes
    )
    assert (
        "ux_company_activation_invitations_pending_code_digest"
        in activation_invitation_indexes
    )
    assert any("activated" in check_sql for check_sql in activation_invitation_checks)
    assert "ux_auth_login_challenges_active_email_type" in login_challenge_indexes


def test_auth_real_flow_migration_downgrades_back_to_wave_d_shape(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_auth_real_flow_migration_downgrades_back_to_wave_d_shape
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'auth_migration_downgrade.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "heads")
    command.downgrade(config, "20260414_0007")

    engine = create_engine(database_url)
    inspector = inspect(engine)
    session_columns = {column["name"] for column in inspector.get_columns("sessions")}
    tables = set(inspector.get_table_names())
    engine.dispose()

    assert "revoked_at" not in session_columns
    assert "auth_login_challenges" not in tables


def test_auth_real_flow_migration_upgrades_historical_identity_rows(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_auth_real_flow_migration_upgrades_historical_identity_rows
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'auth_migration_upgrade_rows.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "20260414_0007")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO companies (id, name) VALUES ('company_seed', 'Seed Co')")
        )
        connection.execute(
            text(
                """
                INSERT INTO sessions (id, company_id, actor_id, actor_type, channel)
                VALUES ('web:desktop:seed-session', 'company_seed', 'user_seed', 'user', 'desktop')
                """
            )
        )
    engine.dispose()

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    with upgraded_engine.begin() as connection:
        upgraded_session = connection.execute(
            text("SELECT revoked_at FROM sessions WHERE id = 'web:desktop:seed-session'")
        ).mappings().one()
        activation_tables = connection.execute(
            text(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                  AND name IN ('company_activation_invitations', 'company_invitations')
                ORDER BY name
                """
            )
        ).scalars().all()
    upgraded_engine.dispose()

    assert activation_tables == ["company_activation_invitations"]
    assert upgraded_session["revoked_at"] is None


def test_auth_real_flow_migration_handles_precreated_login_challenge_table(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_auth_real_flow_migration_handles_precreated_login_challenge_table
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'auth_migration_precreated_challenge_table.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "20260414_0007")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        # 模拟历史脏库状态：DBA/手工脚本提前补了 revoked_at，
        # 但 Alembic 版本仍停在 0007，如果迁移不做列存在性检查会重复加列失败。
        connection.execute(text("ALTER TABLE sessions ADD COLUMN revoked_at DATETIME"))
        # 模拟“登录挑战表已提前建好、但索引未补齐”的真实故障现场；
        # 迁移应当跳过重复建表并补齐缺失索引，而不是直接 DuplicateTable 失败。
        connection.execute(
            text(
                """
                CREATE TABLE auth_login_challenges (
                    id VARCHAR(64) NOT NULL PRIMARY KEY,
                    company_id VARCHAR(64) NOT NULL,
                    user_id VARCHAR(64) NULL,
                    email VARCHAR(320) NOT NULL,
                    challenge_type VARCHAR(32) NOT NULL,
                    secret_hash VARCHAR(128) NOT NULL,
                    status VARCHAR(32) NOT NULL,
                    expires_at DATETIME NOT NULL,
                    consumed_at DATETIME NULL,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    delivery_count INTEGER NOT NULL DEFAULT 1,
                    last_sent_at DATETIME NULL,
                    superseded_by_challenge_id VARCHAR(64) NULL,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )
    engine.dispose()

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    inspector = inspect(upgraded_engine)
    session_columns = {column["name"] for column in inspector.get_columns("sessions")}
    login_challenge_indexes = {
        index["name"] for index in inspector.get_indexes("auth_login_challenges")
    }
    upgraded_engine.dispose()

    assert "revoked_at" in session_columns
    assert "ix_auth_login_challenges_company_id" in login_challenge_indexes
    assert "ux_auth_login_challenges_active_email_type" in login_challenge_indexes


def test_auth_settings_teams_migration_handles_precreated_columns_and_tables(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_auth_settings_teams_migration_handles_precreated_columns_and_tables
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'auth_settings_precreated_shape.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "20260414_0008")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        # 模拟历史脏库：users.display_name 已提前加好，但 Alembic 仍停在 0008，
        # 如果 0009 不做列存在性检查，升级会在重复加列时直接失败。
        connection.execute(text("ALTER TABLE users ADD COLUMN display_name VARCHAR(255)"))
        # 模拟 settings 只提前补了部分 profile 列，迁移应按缺失列补齐，
        # 而不是全量 add 导致重复列报错。
        connection.execute(
            text(
                """
                ALTER TABLE settings
                ADD COLUMN main_business_code VARCHAR(64) NOT NULL DEFAULT 'unknown'
                """
            )
        )
        # 模拟 Teams 表已存在但 team_sync_runs 缺 company_id 索引；
        # 迁移应跳过重复建表并补齐缺失索引。
        connection.execute(
            text(
                """
                CREATE TABLE company_teams_integrations (
                    company_id VARCHAR(64) NOT NULL PRIMARY KEY,
                    teams_tenant_id VARCHAR(128) NOT NULL,
                    client_id VARCHAR(128) NOT NULL,
                    secret_ciphertext TEXT NOT NULL,
                    secret_last_four VARCHAR(8) NOT NULL,
                    connection_status VARCHAR(32) NOT NULL DEFAULT 'configured',
                    last_synced_at DATETIME NULL,
                    last_sync_error TEXT NULL,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE TABLE team_sync_runs (
                    id VARCHAR(64) NOT NULL PRIMARY KEY,
                    company_id VARCHAR(64) NOT NULL,
                    status VARCHAR(32) NOT NULL,
                    started_at DATETIME NOT NULL,
                    finished_at DATETIME NULL,
                    imported_count INTEGER NOT NULL DEFAULT 0,
                    updated_count INTEGER NOT NULL DEFAULT 0,
                    failed_count INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT NULL
                )
                """
            )
        )
    engine.dispose()

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    inspector = inspect(upgraded_engine)
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    team_sync_run_indexes = {
        index["name"] for index in inspector.get_indexes("team_sync_runs")
    }
    upgraded_engine.dispose()

    # AI 编辑注释：0009 仍需兼容历史脏库里提前出现的 `display_name`，
    # 但执行到当前 head 后，0026 会把运行时用户展示名正式收敛为 `users.name`。
    # 因此这里校验最终模型，而不是停留在 0009 的中间态列名。
    assert "name" in user_columns
    assert "display_name" not in user_columns
    assert "ix_team_sync_runs_company_id" in team_sync_run_indexes


def test_invitation_boundary_migration_keeps_single_table_shape(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_invitation_boundary_migration_keeps_single_table_shape
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'auth_invitation_boundary_deprecated.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "20260415_0010")

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    with upgraded_engine.begin() as connection:
        tables = connection.execute(
            text(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                  AND name IN ('company_activation_invitations', 'company_invitations')
                ORDER BY name
                """
            )
        ).scalars().all()
    upgraded_engine.dispose()

    assert tables == ["company_activation_invitations"]


def test_invitation_boundary_migration_upgrades_existing_old_invitation_table(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_invitation_boundary_migration_upgrades_existing_old_invitation_table
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'auth_invitation_boundary_existing_old.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "20260414_0007")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE company_activation_invitations"))
        connection.execute(
            text(
                """
                CREATE TABLE company_invitations (
                    id VARCHAR(64) NOT NULL PRIMARY KEY,
                    company_id VARCHAR(64) NOT NULL,
                    target_email VARCHAR(320) NOT NULL,
                    status VARCHAR(32) NOT NULL,
                    expires_at DATETIME NULL,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO company_invitations (
                    id, company_id, target_email, status
                )
                VALUES (
                    'legacy_invite', 'company_seed', 'legacy@example.com', 'issued'
                )
                """
            )
        )
    engine.dispose()

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    inspector = inspect(upgraded_engine)
    tables = set(inspector.get_table_names())
    activation_invitation_columns = {
        column["name"]
        for column in inspector.get_columns("company_activation_invitations")
    }
    upgraded_engine.dispose()

    assert "company_activation_invitations" in tables
    assert "company_invitations" not in tables
    assert {
        "id",
        "company_id",
        "target_email",
        "invite_code_digest",
        "delivery_mode",
        "status",
        "expires_at",
        "sent_at",
        "last_delivery_error",
        "created_at",
        "updated_at",
    }.issubset(activation_invitation_columns)
