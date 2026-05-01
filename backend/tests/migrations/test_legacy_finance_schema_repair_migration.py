from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_CONFIG_PATH = REPO_ROOT / "alembic.ini"

EXPECTED_CLASSIFICATION_COLUMNS = {
    "id",
    "company_id",
    "transaction_id",
    "invoice_id",
    "pcg_code",
    "classification_status",
    "status",
}

EXPECTED_MATCH_COLUMNS = {
    "id",
    "company_id",
    "approval_ticket_id",
    "transaction_id",
    "match_status",
}

EXPECTED_ALLOCATION_COLUMNS = {
    "id",
    "allocation_group_id",
    "company_id",
    "source_object_type",
    "source_object_id",
    "bank_transaction_id",
    "allocated_amount_minor",
    "currency",
    "match_evidence_json",
}


def _build_alembic_config(database_url: str) -> Config:
    config = Config(str(ALEMBIC_CONFIG_PATH))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def _install_legacy_finance_tables(database_url: str) -> None:
    """把三个核心 finance 真相表伪造成旧 bigint 版结构，复现真实线上漂移场景。"""

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE IF EXISTS reconciliation_allocations")
        connection.exec_driver_sql("DROP TABLE IF EXISTS approval_transaction_matches")
        connection.exec_driver_sql("DROP TABLE IF EXISTS invoice_transaction_matches")
        connection.exec_driver_sql("DROP TABLE IF EXISTS classifications")

        connection.exec_driver_sql(
            """
            CREATE TABLE classifications (
                classification_id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id VARCHAR(64) NOT NULL,
                transaction_id BIGINT NOT NULL,
                invoice_id BIGINT,
                pcg_code VARCHAR(16) NOT NULL,
                pcg_name_fr TEXT NOT NULL,
                pcg_name_en TEXT,
                classification_status VARCHAR(32) NOT NULL,
                reconciliation_status VARCHAR(32),
                confidence FLOAT,
                source VARCHAR(32) NOT NULL,
                reasoning TEXT,
                matched_rule_id VARCHAR(64),
                industry_type VARCHAR(64),
                created_by VARCHAR(32) NOT NULL DEFAULT 'system',
                version_no INTEGER NOT NULL DEFAULT 1,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.exec_driver_sql(
            """
            INSERT INTO classifications (
                company_id,
                transaction_id,
                invoice_id,
                pcg_code,
                pcg_name_fr,
                pcg_name_en,
                classification_status,
                reconciliation_status,
                confidence,
                source,
                reasoning,
                created_by
            ) VALUES (
                '1',
                20001,
                10001,
                '626',
                'Frais postaux et telecommunications',
                'Telecom and Internet',
                'auto_classified',
                'Matched',
                0.95,
                'invoice_inference',
                'legacy sample row',
                'system'
            )
            """
        )

        connection.exec_driver_sql(
            """
            CREATE TABLE invoice_transaction_matches (
                match_id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id VARCHAR(64) NOT NULL,
                invoice_id BIGINT,
                transaction_id BIGINT,
                batch_id VARCHAR(64),
                match_status VARCHAR(32) NOT NULL,
                reconciliation_status VARCHAR(32) NOT NULL,
                score FLOAT,
                match_confidence VARCHAR(16),
                match_source VARCHAR(32),
                candidate_rank INTEGER,
                collision_group_key VARCHAR(128),
                notes TEXT,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.exec_driver_sql(
            """
            INSERT INTO invoice_transaction_matches (
                company_id,
                invoice_id,
                transaction_id,
                batch_id,
                match_status,
                reconciliation_status,
                score,
                match_confidence,
                match_source
            ) VALUES (
                '1',
                10001,
                20001,
                'batch_legacy_001',
                'unique_match',
                'Matched',
                98.5,
                'high',
                'invoice_reference'
            )
            """
        )

        connection.exec_driver_sql(
            """
            CREATE TABLE reconciliation_allocations (
                allocation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                allocation_group_id VARCHAR(64) NOT NULL,
                company_id VARCHAR(64) NOT NULL,
                ticket_id BIGINT,
                source_object_type VARCHAR(32) NOT NULL,
                source_object_id BIGINT NOT NULL,
                bank_transaction_id BIGINT NOT NULL,
                allocated_amount_eur NUMERIC(18, 2) NOT NULL,
                allocation_direction VARCHAR(16) NOT NULL,
                match_mode VARCHAR(32) NOT NULL,
                status VARCHAR(32) NOT NULL,
                confidence FLOAT,
                confirmed_by VARCHAR(64),
                confirmed_at DATETIME,
                notes TEXT,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.exec_driver_sql(
            """
            INSERT INTO reconciliation_allocations (
                allocation_group_id,
                company_id,
                ticket_id,
                source_object_type,
                source_object_id,
                bank_transaction_id,
                allocated_amount_eur,
                allocation_direction,
                match_mode,
                status,
                confidence
            ) VALUES (
                'alloc_legacy_001',
                '1',
                30001,
                'payment',
                30001,
                20051,
                120.00,
                'outbound',
                'auto_1_1',
                'confirmed',
                0.98
            )
            """
        )
    engine.dispose()


def test_legacy_finance_schema_repair_migration_rebuilds_orphan_legacy_tables(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_legacy_finance_schema_repair_migration_rebuilds_orphan_legacy_tables
    复现“数据库已被 stamp 到最新版本，但 classifications / matches / allocations
    仍保留旧 bigint 结构”的真实漂移场景，守护 repair migration 能把这三张表
    重建回当前代码要求的字符串 ID 结构，并清理孤儿 legacy 数据。
    """

    database_url = f"sqlite:///{tmp_path / 'legacy_finance_schema_repair.db'}"
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.delenv("KEEYA_DB_HOST", raising=False)
    monkeypatch.delenv("KEEYA_DB_PORT", raising=False)
    monkeypatch.delenv("KEEYA_DB_NAME", raising=False)
    monkeypatch.delenv("KEEYA_DB_USER", raising=False)
    monkeypatch.delenv("KEEYA_DB_PASSWORD", raising=False)
    config = _build_alembic_config(database_url)

    command.upgrade(config, "20260418_0019")
    _install_legacy_finance_tables(database_url)

    legacy_engine = create_engine(database_url)
    legacy_inspector = inspect(legacy_engine)
    legacy_classification_columns = {
        column["name"] for column in legacy_inspector.get_columns("classifications")
    }
    assert "classification_id" in legacy_classification_columns
    assert "id" not in legacy_classification_columns
    legacy_engine.dispose()

    command.upgrade(config, "heads")

    repaired_engine = create_engine(database_url)
    repaired_inspector = inspect(repaired_engine)

    classification_columns = {
        column["name"] for column in repaired_inspector.get_columns("classifications")
    }
    assert EXPECTED_CLASSIFICATION_COLUMNS.issubset(classification_columns)
    assert "classification_id" not in classification_columns

    match_columns = {
        column["name"] for column in repaired_inspector.get_columns("approval_transaction_matches")
    }
    assert EXPECTED_MATCH_COLUMNS.issubset(match_columns)
    assert "match_id" not in match_columns

    allocation_columns = {
        column["name"]
        for column in repaired_inspector.get_columns("reconciliation_allocations")
    }
    assert EXPECTED_ALLOCATION_COLUMNS.issubset(allocation_columns)
    assert "allocation_id" not in allocation_columns

    with repaired_engine.begin() as connection:
        classification_count = connection.exec_driver_sql(
            "SELECT COUNT(*) FROM classifications"
        ).scalar_one()
        match_count = connection.exec_driver_sql(
            "SELECT COUNT(*) FROM approval_transaction_matches"
        ).scalar_one()
        allocation_count = connection.exec_driver_sql(
            "SELECT COUNT(*) FROM reconciliation_allocations"
        ).scalar_one()

    assert classification_count == 0
    assert match_count == 0
    assert allocation_count == 0
    repaired_engine.dispose()


def test_legacy_finance_schema_repair_migration_refuses_live_company_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_legacy_finance_schema_repair_migration_refuses_live_company_rows
    守护 repair migration 的高风险门禁：当 legacy classifications 已经绑定到
    当前真实 company 时，迁移必须 fail-closed 直接中断，不能为了修类型漂移
    误删活数据。
    """

    database_url = f"sqlite:///{tmp_path / 'legacy_finance_schema_repair_live_rows.db'}"
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.delenv("KEEYA_DB_HOST", raising=False)
    monkeypatch.delenv("KEEYA_DB_PORT", raising=False)
    monkeypatch.delenv("KEEYA_DB_NAME", raising=False)
    monkeypatch.delenv("KEEYA_DB_USER", raising=False)
    monkeypatch.delenv("KEEYA_DB_PASSWORD", raising=False)
    config = _build_alembic_config(database_url)

    command.upgrade(config, "20260418_0019")
    _install_legacy_finance_tables(database_url)

    engine = create_engine(database_url)
    with engine.begin() as connection:
        # 这里显式插入一个当前 companies 里的真实租户，并把 legacy 分类结果挂上去，
        # 用来模拟“旧 bigint 表里已经混入活数据”的危险现场。
        connection.exec_driver_sql(
            """
            INSERT INTO companies (
                id,
                name,
                country_code,
                main_business_code,
                company_scale_code,
                default_locale,
                created_at,
                updated_at
            ) VALUES (
                'company_live_guard',
                'Live Guard Company',
                'FR',
                'unknown',
                '1_10',
                'en-US',
                CURRENT_TIMESTAMP,
                CURRENT_TIMESTAMP
            )
            """
        )
        connection.exec_driver_sql(
            """
            UPDATE classifications
               SET company_id = 'company_live_guard'
             WHERE classification_id = 1
            """
        )
    engine.dispose()

    with pytest.raises(
        RuntimeError,
        match="legacy classifications still contain rows bound to existing companies",
    ):
        command.upgrade(config, "heads")


def test_preset_keyword_rule_override_schema_repair_replaces_legacy_id_primary_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_preset_keyword_rule_override_schema_repair_replaces_legacy_id_primary_key
    复现 Wave B 早期把 `preset_keyword_rule_overrides` 建成字符串 `id` 主键的迁移漂移，
    守护后续 repair migration 会把它重建为正式 `override_id` 结构，并保留业务语义行。
    """

    database_url = f"sqlite:///{tmp_path / 'preset_keyword_rule_override_repair.db'}"
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.delenv("KEEYA_DB_HOST", raising=False)
    monkeypatch.delenv("KEEYA_DB_PORT", raising=False)
    monkeypatch.delenv("KEEYA_DB_NAME", raising=False)
    monkeypatch.delenv("KEEYA_DB_USER", raising=False)
    monkeypatch.delenv("KEEYA_DB_PASSWORD", raising=False)
    config = _build_alembic_config(database_url)

    command.upgrade(config, "20260423_0030")

    legacy_engine = create_engine(database_url)
    with legacy_engine.begin() as connection:
        connection.exec_driver_sql(
            """
            INSERT INTO pcg_categories (
                pcg_code, pcg_class, accounting_standard, chart_version,
                label_fr, label_en, display_name_sme, display_name_fr, display_name_en,
                balance_direction
            ) VALUES (
                '706', 7, 'PCG_2026', '2026.01',
                'Prestations de services', 'Service Revenue',
                'Service Revenue', 'Prestations de services', 'Service Revenue',
                'CREDIT'
            )
            """
        )
        connection.exec_driver_sql(
            """
            INSERT INTO preset_keyword_rules (
                rule_id, rule_name, keywords, default_pcg_code, confidence
            ) VALUES (
                'rule_sales', 'sales rule', '["SALES"]', '706', 0.900
            )
            """
        )
        connection.exec_driver_sql(
            """
            INSERT INTO preset_keyword_rule_overrides (
                id, rule_id, industry_type, override_pcg_code,
                confidence_override, priority_override, override_reason
            ) VALUES (
                'override_rule_sales_service', 'rule_sales', 'service', '706',
                0.950, 120, 'legacy migration fixture'
            )
            """
        )

    legacy_inspector = inspect(legacy_engine)
    legacy_override_columns = {
        column["name"] for column in legacy_inspector.get_columns("preset_keyword_rule_overrides")
    }
    assert "id" in legacy_override_columns
    assert "override_id" not in legacy_override_columns
    legacy_engine.dispose()

    command.upgrade(config, "heads")

    repaired_engine = create_engine(database_url)
    repaired_inspector = inspect(repaired_engine)
    repaired_override_columns = {
        column["name"] for column in repaired_inspector.get_columns("preset_keyword_rule_overrides")
    }
    assert "override_id" in repaired_override_columns
    assert "id" not in repaired_override_columns

    with repaired_engine.begin() as connection:
        repaired_rows = connection.exec_driver_sql(
            """
            SELECT override_id, rule_id, industry_type, override_pcg_code,
                   confidence_override, priority_override, override_reason
            FROM preset_keyword_rule_overrides
            """
        ).fetchall()

    assert len(repaired_rows) == 1
    repaired_row = repaired_rows[0]
    assert repaired_row.rule_id == "rule_sales"
    assert repaired_row.industry_type == "service"
    assert repaired_row.override_pcg_code == "706"
    assert repaired_row.override_reason == "legacy migration fixture"
    repaired_engine.dispose()
