from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

WAVE_B_TABLES = {
    "pcg_categories",
    "company_accounting_profiles",
    "preset_keyword_rules",
    "preset_keyword_rule_overrides",
    "approval_transaction_matches",
    "reconciliation_allocations",
}

EXPECTED_TRANSACTION_COLUMNS = {
    "counterparty_name",
    "description",
    "bank_reference",
    "reconciliation_status",
    "original_currency",
    "original_amount_minor",
}

EXPECTED_INVOICE_COLUMNS = {
    "supplier_name",
    "invoice_number",
    "invoice_date",
    "invoice_amount_minor",
    "suggested_pcg_code",
    "ocr_confidence",
    "invoice_status",
}

EXPECTED_CLASSIFICATION_COLUMNS = {
    "invoice_id",
    "pcg_name_fr",
    "pcg_name_en",
    "pcg_name_zh",
    "classification_status",
    "reconciliation_status",
    "confidence",
    "source",
    "reasoning",
    "matched_rule_id",
    "industry_type",
    "created_by",
    "version_no",
}

EXPECTED_APPROVAL_COLUMNS = {
    "counterparty_name",
    "expected_date",
    "due_date",
    "external_reference",
}

EXPECTED_APPROVAL_MATCH_COLUMNS = {
    "approval_ticket_id",
    "transaction_id",
    "match_status",
    "reconciliation_status",
}

EXPECTED_RULE_OVERRIDE_COLUMNS = {
    "override_id",
    "rule_id",
    "industry_type",
    "override_pcg_code",
    "confidence_override",
    "priority_override",
    "override_reason",
}

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_CONFIG_PATH = REPO_ROOT / "alembic.ini"


def _build_alembic_config(database_url: str) -> Config:
    config = Config(str(ALEMBIC_CONFIG_PATH))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_wave_b_migration_upgrades_and_downgrades_on_sqlite(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_wave_b_migration_upgrades_and_downgrades_on_sqlite
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'wave_b.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    inspector = inspect(upgraded_engine)
    upgraded_tables = set(inspector.get_table_names())
    assert WAVE_B_TABLES.issubset(upgraded_tables)

    transaction_columns = {column["name"] for column in inspector.get_columns("transactions")}
    assert EXPECTED_TRANSACTION_COLUMNS.issubset(transaction_columns)

    invoice_columns = {column["name"] for column in inspector.get_columns("invoices")}
    assert EXPECTED_INVOICE_COLUMNS.issubset(invoice_columns)

    classification_columns = {
        column["name"] for column in inspector.get_columns("classifications")
    }
    assert EXPECTED_CLASSIFICATION_COLUMNS.issubset(classification_columns)

    approval_columns = {
        column["name"] for column in inspector.get_columns("approval_tickets")
    }
    assert EXPECTED_APPROVAL_COLUMNS.issubset(approval_columns)

    approval_match_columns = {
        column["name"] for column in inspector.get_columns("approval_transaction_matches")
    }
    assert EXPECTED_APPROVAL_MATCH_COLUMNS.issubset(approval_match_columns)

    rule_override_columns = {
        column["name"] for column in inspector.get_columns("preset_keyword_rule_overrides")
    }
    assert EXPECTED_RULE_OVERRIDE_COLUMNS.issubset(rule_override_columns)
    assert "id" not in rule_override_columns
    upgraded_engine.dispose()

    command.downgrade(config, "20260414_0005")

    downgraded_engine = create_engine(database_url)
    downgraded_inspector = inspect(downgraded_engine)
    downgraded_tables = set(downgraded_inspector.get_table_names())
    assert not WAVE_B_TABLES.intersection(downgraded_tables)

    downgraded_transaction_columns = {
        column["name"] for column in downgraded_inspector.get_columns("transactions")
    }
    assert not EXPECTED_TRANSACTION_COLUMNS.intersection(downgraded_transaction_columns)
    downgraded_engine.dispose()


def test_classifications_pcg_name_zh_migration_is_idempotent_when_column_already_exists(
    tmp_path: Path,
) -> None:
    """物理列已存在但 revision 落后时，升级到 heads 仍应成功。"""

    database_url = f"sqlite:///{tmp_path / 'wave_b_existing_pcg_name_zh.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "20260425_0036")

    drifted_engine = create_engine(database_url)
    with drifted_engine.begin() as connection:
        # 模拟共享开发库被其他初始化路径提前加列，但 Alembic 版本仍停在 0036。
        connection.exec_driver_sql("ALTER TABLE classifications ADD COLUMN pcg_name_zh TEXT")
    drifted_columns = {
        column["name"] for column in inspect(drifted_engine).get_columns("classifications")
    }
    assert "pcg_name_zh" in drifted_columns
    drifted_engine.dispose()

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    upgraded_columns = {
        column["name"] for column in inspect(upgraded_engine).get_columns("classifications")
    }
    assert "pcg_name_zh" in upgraded_columns
    upgraded_engine.dispose()
