from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

FINANCE_OBJECT_TABLES = {
    "source_files",
    "bank_accounts",
    "invoices",
    "transactions",
    "classifications",
    "reconciliation_links",
}

EXPECTED_SOURCE_FILE_COLUMNS = {
    "id",
    "company_id",
    "storage_key",
    "original_filename",
    "mime_type",
    "file_size",
    "checksum",
    "source_channel",
    "uploader_id",
    "preview_url",
    "download_url",
    "created_at",
    "updated_at",
}

EXPECTED_TRANSACTION_COLUMNS = {
    "id",
    "company_id",
    "bank_account_id",
    "source_file_id",
    "booked_at",
    "amount_minor",
    "currency",
    "created_at",
    "updated_at",
}

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_CONFIG_PATH = REPO_ROOT / "alembic.ini"


def _build_alembic_config(database_url: str) -> Config:
    config = Config(str(ALEMBIC_CONFIG_PATH))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_finance_object_migration_upgrades_and_downgrades_on_sqlite(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_finance_object_migration_upgrades_and_downgrades_on_sqlite
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'finance_objects.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    inspector = inspect(upgraded_engine)
    upgraded_tables = set(inspector.get_table_names())
    assert FINANCE_OBJECT_TABLES.issubset(upgraded_tables)

    source_file_columns = {column["name"] for column in inspector.get_columns("source_files")}
    assert EXPECTED_SOURCE_FILE_COLUMNS.issubset(source_file_columns)

    transaction_columns = {column["name"] for column in inspector.get_columns("transactions")}
    assert EXPECTED_TRANSACTION_COLUMNS.issubset(transaction_columns)
    upgraded_engine.dispose()

    command.downgrade(config, "20260411_0001")

    downgraded_engine = create_engine(database_url)
    downgraded_tables = set(inspect(downgraded_engine).get_table_names())
    assert not FINANCE_OBJECT_TABLES.intersection(downgraded_tables)
    downgraded_engine.dispose()


def test_source_files_original_filename_repair_handles_head_stamped_missing_column(
    tmp_path: Path,
) -> None:
    """已标记到 0030 但物理列缺失时，后续 upgrade heads 必须补回列。

    中文注释：这个测试复现本地/共享库被 stamp 到 head，但 `source_files`
    物理结构仍停留在 `20260411_0002` 的漂移现场。修复必须通过新的后续
    revision 生效，因为历史 `20260423_0029` 已经被 Alembic 视为执行过。
    """
    database_url = f"sqlite:///{tmp_path / 'source_file_original_filename_repair.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "20260423_0030")

    drifted_engine = create_engine(database_url)
    with drifted_engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE source_files DROP COLUMN original_filename")
    drifted_columns = {
        column["name"] for column in inspect(drifted_engine).get_columns("source_files")
    }
    assert "original_filename" not in drifted_columns
    drifted_engine.dispose()

    command.upgrade(config, "heads")

    repaired_engine = create_engine(database_url)
    repaired_columns = {
        column["name"] for column in inspect(repaired_engine).get_columns("source_files")
    }
    assert "original_filename" in repaired_columns
    repaired_engine.dispose()


def test_source_files_original_filename_repair_handles_0031_stamped_missing_column(
    tmp_path: Path,
) -> None:
    """0031 已经被标记但物理列仍缺失时，后续 heads 仍必须补回列。"""
    database_url = f"sqlite:///{tmp_path / 'source_file_original_filename_repair_0031.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "20260423_0031")

    drifted_engine = create_engine(database_url)
    with drifted_engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE source_files DROP COLUMN original_filename")
    drifted_columns = {
        column["name"] for column in inspect(drifted_engine).get_columns("source_files")
    }
    assert "original_filename" not in drifted_columns
    drifted_engine.dispose()

    command.upgrade(config, "heads")

    repaired_engine = create_engine(database_url)
    repaired_columns = {
        column["name"] for column in inspect(repaired_engine).get_columns("source_files")
    }
    assert "original_filename" in repaired_columns
    repaired_engine.dispose()
