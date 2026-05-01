from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_CONFIG_PATH = REPO_ROOT / "alembic.ini"


def _build_alembic_config(database_url: str) -> Config:
    config = Config(str(ALEMBIC_CONFIG_PATH))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_identity_settings_profile_migration_adds_company_and_teams_tables(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_identity_settings_profile_migration_adds_company_and_teams_tables
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'identity_settings_profile.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "heads")

    engine = create_engine(database_url)
    inspector = inspect(engine)
    company_columns = {column["name"] for column in inspector.get_columns("companies")}
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    integration_columns = {
        column["name"] for column in inspector.get_columns("company_teams_integrations")
    }
    sync_run_columns = {column["name"] for column in inspector.get_columns("team_sync_runs")}
    tables = set(inspector.get_table_names())
    engine.dispose()

    assert {
        "main_business_code",
        "company_scale_code",
        "default_locale",
        "updated_at",
        "consent_agreed_at",
    }.issubset(company_columns)
    assert "settings" not in tables
    assert {
        "password_hash",
        "name",
        "is_active",
        "last_login_at",
    }.issubset(user_columns)
    assert "role" not in user_columns
    assert "display_name" not in user_columns
    assert "user_company_access" in tables
    assert "company_teams_integrations" in tables
    assert {
        "company_id",
        "teams_tenant_id",
        "client_id",
        "secret_ciphertext",
        "secret_last_four",
        "connection_status",
        "last_synced_at",
        "last_sync_error",
        "created_at",
        "updated_at",
    }.issubset(integration_columns)
    assert {
        "id",
        "company_id",
        "status",
        "started_at",
        "finished_at",
        "imported_count",
        "updated_count",
        "failed_count",
        "error_message",
    }.issubset(sync_run_columns)


def test_identity_settings_profile_migration_downgrades_to_auth_real_flow(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_identity_settings_profile_migration_downgrades_to_auth_real_flow
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'identity_settings_profile_downgrade.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "heads")
    command.downgrade(config, "20260414_0008")

    engine = create_engine(database_url)
    inspector = inspect(engine)
    company_columns = {column["name"] for column in inspector.get_columns("companies")}
    settings_columns = {column["name"] for column in inspector.get_columns("settings")}
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    tables = set(inspector.get_table_names())
    engine.dispose()

    assert "main_business_code" not in company_columns
    assert "company_scale_code" not in company_columns
    assert "default_locale" not in company_columns
    assert "consent_agreed_at" not in company_columns
    assert "updated_at" not in company_columns
    assert "main_business_code" not in settings_columns
    assert "company_scale_code" not in settings_columns
    assert "default_locale" not in settings_columns
    assert "updated_at" not in settings_columns
    assert "role" not in user_columns
    assert "display_name" not in user_columns
    assert "company_teams_integrations" not in tables
    assert "team_sync_runs" not in tables


def test_identity_settings_profile_head_cleans_up_stray_users_role_column(
    tmp_path: Path,
) -> None:
    """head 迁移应能清理早期工作树遗留的 users.role 漂移列。"""

    database_url = f"sqlite:///{tmp_path / 'identity_settings_profile_role_cleanup.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "20260421_0026")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE users ADD COLUMN role VARCHAR(64)"))
    engine.dispose()

    command.upgrade(config, "heads")

    repaired_engine = create_engine(database_url)
    repaired_user_columns = {
        column["name"] for column in inspect(repaired_engine).get_columns("users")
    }
    repaired_engine.dispose()

    assert "role" not in repaired_user_columns
