from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

IDENTITY_TABLES = {
    "companies",
    "users",
    "user_company_access",
    "sessions",
    "company_activation_invitations",
    "teams_user_bindings",
}

BACKEND_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_CONFIG_PATH = BACKEND_ROOT / "alembic.ini"


def _build_alembic_config(database_url: str) -> Config:
    config = Config(str(ALEMBIC_CONFIG_PATH))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_identity_migration_upgrades_and_downgrades_on_sqlite(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_identity_migration_upgrades_and_downgrades_on_sqlite
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'identity.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    upgraded_tables = set(inspect(upgraded_engine).get_table_names())
    assert IDENTITY_TABLES.issubset(upgraded_tables)
    upgraded_engine.dispose()

    command.downgrade(config, "base")

    downgraded_engine = create_engine(database_url)
    downgraded_tables = set(inspect(downgraded_engine).get_table_names())
    assert not IDENTITY_TABLES.intersection(downgraded_tables)
    downgraded_engine.dispose()
