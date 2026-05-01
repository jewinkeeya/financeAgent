from __future__ import annotations

import logging
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError

from keeya_api.constants.posting import SUPPORTED_APPROVAL_POSTING_LINK_TICKET_TYPES

WAVE_D_TABLES = {
    "approval_posting_links",
    "accounting_events",
    "accounting_periods",
    "collection_revenue_links",
    "posting_batches",
    "posting_rule_templates",
    "journal_entries",
    "journal_lines",
    "ledger_account_balances",
}

EXPECTED_APPROVAL_POSTING_LINK_COLUMNS = {
    "ticket_id",
    "ticket_type",
    "allocation_group_id",
    "payment_execution_ref",
    "payment_export_batch_no",
    "approval_display_ref",
    "bank_reference_json",
    "posting_status",
    "posting_refs_json",
    "last_posted_at",
}

EXPECTED_ACCOUNTING_EVENT_COLUMNS = {
    "event_id",
    "event_type",
    "source_type",
    "source_id",
    "source_version",
    "scenario_code",
    "accounting_date",
    "amount_minor",
    "currency",
    "idempotency_key",
    "status",
    "payload_json",
}

EXPECTED_ACCOUNTING_PERIOD_COLUMNS = {
    "company_id",
    "fiscal_year",
    "period_key",
    "status",
    "closed_at",
    "reopened_by",
    "reopen_reason",
    "reopened_at",
}

EXPECTED_POSTING_BATCH_COLUMNS = {
    "company_id",
    "period_id",
    "batch_code",
    "trigger_mode",
    "status",
    "source_event_ids_json",
    "template_codes_json",
}

EXPECTED_COLLECTION_REVENUE_LINK_COLUMNS = {
    "company_id",
    "collection_ticket_id",
    "revenue_ticket_id",
    "link_type",
    "linked_by",
    "linked_at",
    "notes",
}

EXPECTED_JOURNAL_ENTRY_COLUMNS = {
    "source_event_id",
    "entry_no",
    "entry_date",
    "entry_type",
    "status",
    "posting_batch_id",
}

EXPECTED_ACCOUNTING_EVENT_SOURCE_TYPES = {
    "approval_ticket",
    "approval_voucher",
    "bank_transaction",
    "allocation_group",
    "manual_adjustment",
    "close_run",
}

REPO_ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = REPO_ROOT.parent
ALEMBIC_CONFIG_PATH = REPO_ROOT / "alembic.ini"


def _build_alembic_config(database_url: str) -> Config:
    config = Config(str(ALEMBIC_CONFIG_PATH))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_wave_d_migration_keeps_existing_application_loggers_enabled(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_wave_d_migration_keeps_existing_application_loggers_enabled
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'wave_d_logger_side_effect.db'}"
    config = _build_alembic_config(database_url)
    posting_logger = logging.getLogger("keeya_api.application.posting_bridge")
    original_disabled = posting_logger.disabled
    posting_logger.disabled = False

    try:
        # 这里直接守护“迁移执行不能静默既有业务 logger”这个回归点，因为之前的
        # 真实故障就是 migration 先跑后，把 posting telemetry logger 关掉，导致
        # API 行为成功但 caplog 再也抓不到审计事件。
        command.upgrade(config, "heads")
        assert posting_logger.disabled is False
    finally:
        posting_logger.disabled = original_disabled


def test_wave_d_migration_upgrades_and_downgrades_on_sqlite(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_wave_d_migration_upgrades_and_downgrades_on_sqlite
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'wave_d.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    inspector = inspect(upgraded_engine)
    upgraded_tables = set(inspector.get_table_names())
    assert WAVE_D_TABLES.issubset(upgraded_tables)

    approval_posting_link_columns = {
        column["name"] for column in inspector.get_columns("approval_posting_links")
    }
    assert EXPECTED_APPROVAL_POSTING_LINK_COLUMNS.issubset(approval_posting_link_columns)

    accounting_event_columns = {
        column["name"] for column in inspector.get_columns("accounting_events")
    }
    assert EXPECTED_ACCOUNTING_EVENT_COLUMNS.issubset(accounting_event_columns)
    assert "id" not in accounting_event_columns

    accounting_period_columns = {
        column["name"] for column in inspector.get_columns("accounting_periods")
    }
    assert EXPECTED_ACCOUNTING_PERIOD_COLUMNS.issubset(accounting_period_columns)

    posting_batch_columns = {
        column["name"] for column in inspector.get_columns("posting_batches")
    }
    assert EXPECTED_POSTING_BATCH_COLUMNS.issubset(posting_batch_columns)

    collection_revenue_link_columns = {
        column["name"] for column in inspector.get_columns("collection_revenue_links")
    }
    assert EXPECTED_COLLECTION_REVENUE_LINK_COLUMNS.issubset(
        collection_revenue_link_columns
    )

    unique_constraints = inspector.get_unique_constraints("collection_revenue_links")
    assert any(
        constraint["column_names"]
        == ["company_id", "collection_ticket_id", "revenue_ticket_id"]
        for constraint in unique_constraints
    )

    bridge_indexes = inspector.get_indexes("collection_revenue_links")
    indexed_column_sets = {
        tuple(index["column_names"])
        for index in bridge_indexes
    }
    assert ("company_id", "collection_ticket_id", "linked_at") in indexed_column_sets
    assert ("company_id", "revenue_ticket_id", "linked_at") in indexed_column_sets

    journal_entry_columns = {
        column["name"] for column in inspector.get_columns("journal_entries")
    }
    assert EXPECTED_JOURNAL_ENTRY_COLUMNS.issubset(journal_entry_columns)
    upgraded_engine.dispose()

    command.downgrade(config, "20260414_0006")

    downgraded_engine = create_engine(database_url)
    downgraded_inspector = inspect(downgraded_engine)
    downgraded_tables = set(downgraded_inspector.get_table_names())
    assert not WAVE_D_TABLES.intersection(downgraded_tables)
    assert {
        "pcg_categories",
        "classifications",
        "reconciliation_allocations",
    }.issubset(downgraded_tables)
    downgraded_engine.dispose()


def test_wave_d_migration_rejects_invalid_journal_truth_rows(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_wave_d_migration_rejects_invalid_journal_truth_rows
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'wave_d_constraints.db'}"
    config = _build_alembic_config(database_url)
    command.upgrade(config, "heads")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO companies (id, name, country_code) "
            "VALUES ('company_demo', 'Demo Company', 'FR')"
        )
        connection.exec_driver_sql(
            """
            INSERT INTO pcg_categories (
                pcg_code,
                pcg_class,
                label_fr,
                display_name_sme,
                display_name_fr
            ) VALUES ('626', 6, 'Telecom', 'Telecom', 'Telecom')
            """
        )

        with pytest.raises(IntegrityError):
            connection.exec_driver_sql(
                """
                INSERT INTO journal_entries (
                    id,
                    company_id,
                    source_event_id,
                    entry_no,
                    entry_date,
                    entry_type,
                    status,
                    total_debit_minor,
                    total_credit_minor,
                    is_balanced
                ) VALUES (
                    'entry_invalid_balance',
                    'company_demo',
                    'event_1',
                    'JE-INVALID-BALANCE',
                    CURRENT_TIMESTAMP,
                    'recognition',
                    'posted',
                    100,
                    0,
                    1
                )
                """
            )

        with pytest.raises(IntegrityError):
            connection.exec_driver_sql(
                """
                INSERT INTO journal_entries (
                    id,
                    company_id,
                    source_event_id,
                    entry_no,
                    entry_date,
                    entry_type,
                    status,
                    total_debit_minor,
                    total_credit_minor,
                    is_balanced
                ) VALUES (
                    'entry_invalid_status',
                    'company_demo',
                    'event_2',
                    'JE-INVALID-STATUS',
                    CURRENT_TIMESTAMP,
                    'recognition',
                    'broken',
                    100,
                    100,
                    1
                )
                """
            )

        connection.exec_driver_sql(
            """
            INSERT INTO journal_entries (
                id,
                company_id,
                source_event_id,
                entry_no,
                entry_date,
                entry_type,
                status,
                total_debit_minor,
                total_credit_minor,
                is_balanced
            ) VALUES (
                'entry_valid',
                'company_demo',
                'event_3',
                'JE-VALID',
                CURRENT_TIMESTAMP,
                'recognition',
                'posted',
                100,
                100,
                1
            )
            """
        )

        with pytest.raises(IntegrityError):
            connection.exec_driver_sql(
                """
                INSERT INTO journal_lines (
                    id,
                    entry_id,
                    line_no,
                    pcg_code,
                    debit_amount_minor,
                    credit_amount_minor
                ) VALUES (
                    'line_invalid_both_sides',
                    'entry_valid',
                    1,
                    '626',
                    100,
                    100
                )
                """
            )

    engine.dispose()


def test_wave_d_migration_allows_formal_approval_posting_link_ticket_types(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_wave_d_migration_allows_formal_approval_posting_link_ticket_types
    `approval_posting_links.ticket_type` 必须直接允许 posting 支持的正式审批单类型，
    同时拒绝旧 `payment / collection` 桥接大类，避免 PostgreSQL 运行库和应用层枚举分叉。
    """
    database_url = f"sqlite:///{tmp_path / 'wave_d_posting_link_ticket_type.db'}"
    config = _build_alembic_config(database_url)
    command.upgrade(config, "heads")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO companies (id, name, country_code) "
            "VALUES ('company_demo', 'Demo Company', 'FR')"
        )
        for ticket_type in SUPPORTED_APPROVAL_POSTING_LINK_TICKET_TYPES:
            connection.exec_driver_sql(
                """
                INSERT INTO approval_posting_links (
                    id,
                    company_id,
                    ticket_id,
                    ticket_type
                ) VALUES (?, 'company_demo', ?, ?)
                """,
                (
                    f"plink_{ticket_type}",
                    f"approval_{ticket_type}",
                    ticket_type,
                ),
            )

        for legacy_ticket_type in ("payment", "collection"):
            with pytest.raises(IntegrityError):
                connection.exec_driver_sql(
                    """
                    INSERT INTO approval_posting_links (
                        id,
                        company_id,
                        ticket_id,
                        ticket_type
                    ) VALUES (?, 'company_demo', ?, ?)
                    """,
                    (
                        f"plink_legacy_{legacy_ticket_type}",
                        f"approval_legacy_{legacy_ticket_type}",
                        legacy_ticket_type,
                    ),
                )
    engine.dispose()


def test_wave_d_migration_handles_precreated_ledger_control_tables(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_wave_d_migration_handles_precreated_ledger_control_tables
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'wave_d_precreated_ledger_control.db'}"
    config = _build_alembic_config(database_url)
    command.upgrade(config, "20260415_0010")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        # 模拟历史脏库：period / batch 表已提前建好，但 Alembic 版本未前进。
        # 0011 必须幂等补齐索引并继续升级，而不是重复建表报 DuplicateTable。
        connection.exec_driver_sql(
            """
            CREATE TABLE accounting_periods (
                id VARCHAR(64) NOT NULL PRIMARY KEY,
                company_id VARCHAR(64) NOT NULL,
                fiscal_year INTEGER NOT NULL,
                period_key VARCHAR(16) NOT NULL,
                status VARCHAR(32) NOT NULL DEFAULT 'open',
                lock_version INTEGER NOT NULL DEFAULT 0,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.exec_driver_sql(
            """
            CREATE TABLE posting_batches (
                id VARCHAR(64) NOT NULL PRIMARY KEY,
                company_id VARCHAR(64) NOT NULL,
                period_id VARCHAR(64) NOT NULL,
                batch_code VARCHAR(128) NOT NULL,
                trigger_mode VARCHAR(32) NOT NULL,
                status VARCHAR(32) NOT NULL DEFAULT 'posted',
                source_event_ids_json JSON NOT NULL DEFAULT '[]',
                template_codes_json JSON NOT NULL DEFAULT '[]',
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        # 模拟 journal_entries 已提前补了 posting_batch_id，
        # 迁移应避免重复加列并补齐 FK/索引。
        connection.exec_driver_sql(
            "ALTER TABLE journal_entries ADD COLUMN posting_batch_id VARCHAR(64)"
        )
    engine.dispose()

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    inspector = inspect(upgraded_engine)
    accounting_period_indexes = {
        index["name"] for index in inspector.get_indexes("accounting_periods")
    }
    posting_batch_indexes = {
        index["name"] for index in inspector.get_indexes("posting_batches")
    }
    journal_entry_columns = {
        column["name"] for column in inspector.get_columns("journal_entries")
    }
    journal_entry_indexes = {
        index["name"] for index in inspector.get_indexes("journal_entries")
    }
    upgraded_engine.dispose()

    assert "ix_accounting_periods_company_id" in accounting_period_indexes
    assert "ix_accounting_periods_fiscal_year" in accounting_period_indexes
    assert "ix_accounting_periods_period_key" in accounting_period_indexes
    assert "ix_posting_batches_company_id" in posting_batch_indexes
    assert "ix_posting_batches_period_id" in posting_batch_indexes
    assert "posting_batch_id" in journal_entry_columns
    assert "ix_journal_entries_posting_batch_id" in journal_entry_indexes


def test_wave_d_migration_handles_legacy_collection_revenue_link_id_column(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_wave_d_migration_handles_legacy_collection_revenue_link_id_column
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'wave_d_legacy_collection_revenue_links.db'}"
    config = _build_alembic_config(database_url)
    command.upgrade(config, "20260415_0011")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        # 模拟历史库使用 `link_id` 列名与旧索引命名，
        # 0012 升级应把主键列修正为 `id`，并保持索引列组合可用。
        connection.exec_driver_sql(
            """
            CREATE TABLE collection_revenue_links (
                link_id VARCHAR(64) NOT NULL PRIMARY KEY,
                company_id VARCHAR(64) NOT NULL,
                collection_ticket_id VARCHAR(64) NOT NULL,
                revenue_ticket_id VARCHAR(64) NOT NULL,
                link_type VARCHAR(32) NOT NULL,
                linked_by VARCHAR(64),
                linked_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                notes TEXT
            )
            """
        )
        connection.exec_driver_sql(
            """
            CREATE UNIQUE INDEX uq_collection_revenue_links
            ON collection_revenue_links (company_id, collection_ticket_id, revenue_ticket_id)
            """
        )
        connection.exec_driver_sql(
            """
            CREATE INDEX idx_collection_revenue_links_company_collection
            ON collection_revenue_links (company_id, collection_ticket_id, linked_at)
            """
        )
        connection.exec_driver_sql(
            """
            CREATE INDEX idx_collection_revenue_links_company_revenue
            ON collection_revenue_links (company_id, revenue_ticket_id, linked_at)
            """
        )
    engine.dispose()

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    inspector = inspect(upgraded_engine)
    collection_revenue_columns = {
        column["name"] for column in inspector.get_columns("collection_revenue_links")
    }
    collection_revenue_indexes = inspector.get_indexes("collection_revenue_links")
    indexed_column_sets = {
        tuple(index["column_names"])
        for index in collection_revenue_indexes
    }
    unique_index_column_sets = {
        tuple(index["column_names"])
        for index in collection_revenue_indexes
        if index.get("unique")
    }
    collection_revenue_uniques = inspector.get_unique_constraints("collection_revenue_links")
    unique_column_sets = {
        tuple(constraint["column_names"])
        for constraint in collection_revenue_uniques
    }
    upgraded_engine.dispose()

    assert "id" in collection_revenue_columns
    assert "link_id" not in collection_revenue_columns
    assert ("company_id", "collection_ticket_id", "linked_at") in indexed_column_sets
    assert ("company_id", "revenue_ticket_id", "linked_at") in indexed_column_sets
    assert (
        ("company_id", "collection_ticket_id", "revenue_ticket_id") in unique_column_sets
        or ("company_id", "collection_ticket_id", "revenue_ticket_id")
        in unique_index_column_sets
    )


def test_wave_d_migration_repairs_legacy_event_type_checks_for_direct_bank_expense(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_wave_d_migration_repairs_legacy_event_type_checks_for_direct_bank_expense
    复现真实 PostgreSQL 漂移：代码已经会生成 `direct_bank_expense`，但历史库里的
    `accounting_events / posting_rule_templates` 仍保留旧的 event_type check。
    升级到最新 migration 后，这两个表都必须接受 `direct_bank_expense`，
    否则 debug pipeline 和正式 direct bank expense prepare 都会在插入事件时 500。
    """

    database_url = f"sqlite:///{tmp_path / 'wave_d_direct_bank_expense_check_repair.db'}"
    config = _build_alembic_config(database_url)
    command.upgrade(config, "20260423_0033")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO companies (id, name, country_code) "
            "VALUES ('company_demo', 'Demo Company', 'FR')"
        )
        connection.exec_driver_sql("DROP TABLE posting_rule_templates")
        connection.exec_driver_sql("DROP TABLE accounting_events")
        connection.exec_driver_sql(
            """
            CREATE TABLE posting_rule_templates (
                id VARCHAR(64) NOT NULL PRIMARY KEY,
                company_id VARCHAR(64) NOT NULL,
                template_code VARCHAR(64) NOT NULL,
                event_type VARCHAR(64) NOT NULL,
                scenario_code VARCHAR(64) NOT NULL,
                entry_mode VARCHAR(16) NOT NULL,
                line_matrix_json JSON NOT NULL,
                dimension_policy_json JSON NOT NULL DEFAULT '{}',
                active_version INTEGER NOT NULL DEFAULT 1,
                is_active BOOLEAN NOT NULL DEFAULT 1,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT posting_rule_templates_event_type_check CHECK (
                    event_type IN (
                        'employee_reimbursement_recognition',
                        'employee_reimbursement_settlement',
                        'expense_recognition',
                        'supplier_settlement',
                        'revenue_recognition',
                        'customer_collection',
                        'reversal_or_adjustment',
                        'period_close'
                    )
                )
            )
            """
        )
        connection.exec_driver_sql(
            """
            CREATE TABLE accounting_events (
                event_id VARCHAR(64) NOT NULL PRIMARY KEY,
                company_id VARCHAR(64) NOT NULL,
                event_type VARCHAR(64) NOT NULL,
                source_type VARCHAR(32) NOT NULL,
                source_id VARCHAR(64) NOT NULL,
                source_version INTEGER NOT NULL DEFAULT 1,
                scenario_code VARCHAR(64) NOT NULL,
                accounting_date DATETIME NOT NULL,
                amount_minor INTEGER NOT NULL,
                currency VARCHAR(3) NOT NULL DEFAULT 'EUR',
                idempotency_key VARCHAR(255) NOT NULL,
                status VARCHAR(32) NOT NULL DEFAULT 'pending',
                payload_json JSON NOT NULL DEFAULT '{}',
                created_by VARCHAR(64) NOT NULL DEFAULT 'system',
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT accounting_events_event_type_check CHECK (
                    event_type IN (
                        'employee_reimbursement_recognition',
                        'employee_reimbursement_settlement',
                        'expense_recognition',
                        'supplier_settlement',
                        'revenue_recognition',
                        'customer_collection',
                        'reversal_or_adjustment',
                        'period_close'
                    )
                )
            )
            """
        )
        connection.exec_driver_sql(
            """
            INSERT INTO posting_rule_templates (
                id,
                company_id,
                template_code,
                event_type,
                scenario_code,
                entry_mode,
                line_matrix_json,
                dimension_policy_json,
                active_version,
                is_active
            ) VALUES (
                'tpl_expense_recognition_v1',
                'company_demo',
                'tpl_expense_recognition_v1',
                'expense_recognition',
                'default',
                'recognition',
                '[]',
                '{}',
                1,
                1
            )
            """
        )
        connection.exec_driver_sql(
            """
            INSERT INTO accounting_events (
                event_id,
                company_id,
                event_type,
                source_type,
                source_id,
                source_version,
                scenario_code,
                accounting_date,
                amount_minor,
                currency,
                idempotency_key,
                status,
                payload_json,
                created_by
            ) VALUES (
                'event_expense_recognition_1',
                'company_demo',
                'expense_recognition',
                'approval_ticket',
                'ticket_demo_1',
                1,
                'default',
                CURRENT_TIMESTAMP,
                1599,
                'EUR',
                'expense_recognition:company_demo:ticket_demo_1:1',
                'drafted',
                '{}',
                'system'
            )
            """
        )
    engine.dispose()

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    with upgraded_engine.begin() as connection:
        connection.exec_driver_sql(
            """
            INSERT INTO posting_rule_templates (
                id,
                company_id,
                template_code,
                event_type,
                scenario_code,
                entry_mode,
                line_matrix_json,
                dimension_policy_json,
                active_version,
                is_active
            ) VALUES (
                'tpl_direct_bank_expense_v1',
                'company_demo',
                'tpl_direct_bank_expense_v1',
                'direct_bank_expense',
                'default',
                'recognition',
                '[]',
                '{}',
                1,
                1
            )
            """
        )
        connection.exec_driver_sql(
            """
            INSERT INTO accounting_events (
                event_id,
                company_id,
                event_type,
                source_type,
                source_id,
                source_version,
                scenario_code,
                accounting_date,
                amount_minor,
                currency,
                idempotency_key,
                status,
                payload_json,
                created_by
            ) VALUES (
                'event_direct_bank_expense_1',
                'company_demo',
                'direct_bank_expense',
                'bank_transaction',
                'txn_demo_1',
                1,
                'default',
                CURRENT_TIMESTAMP,
                1599,
                'EUR',
                'direct_bank_expense:company_demo:txn_demo_1:1',
                'drafted',
                '{}',
                'system'
            )
            """
        )
        with pytest.raises(IntegrityError):
            connection.exec_driver_sql(
                """
                INSERT INTO accounting_events (
                    event_id,
                    company_id,
                    event_type,
                    source_type,
                    source_id,
                    source_version,
                    scenario_code,
                    accounting_date,
                    amount_minor,
                    currency,
                    idempotency_key,
                    status,
                    payload_json,
                    created_by
                ) VALUES (
                    'event_unknown_type_1',
                    'company_demo',
                    'unknown_event_type',
                    'bank_transaction',
                    'txn_demo_2',
                    1,
                    'default',
                    CURRENT_TIMESTAMP,
                    1599,
                    'EUR',
                    'unknown_event_type:company_demo:txn_demo_2:1',
                    'drafted',
                    '{}',
                    'system'
                )
                """
            )
    upgraded_engine.dispose()


def test_wave_d_migration_expands_accounting_event_source_identity(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_wave_d_migration_expands_accounting_event_source_identity
    复现旧库 `source_type` 只允许四值、`source_id` 仍按数字 ID 理解的漂移。
    09.05 的清账追溯要求 settlement 以 allocation_group 为 source，
    voucher recognition 以 source_line 为 source，因此升级后必须接受字符串 ID，
    并拒绝未知 source_type。
    """

    database_url = f"sqlite:///{tmp_path / 'wave_d_source_identity_repair.db'}"
    config = _build_alembic_config(database_url)
    command.upgrade(config, "20260423_0033")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO companies (id, name, country_code) "
            "VALUES ('company_demo', 'Demo Company', 'FR')"
        )
        connection.exec_driver_sql("DROP TABLE accounting_events")
        connection.exec_driver_sql(
            """
            CREATE TABLE accounting_events (
                event_id VARCHAR(64) NOT NULL PRIMARY KEY,
                company_id VARCHAR(64) NOT NULL,
                event_type VARCHAR(64) NOT NULL,
                source_type VARCHAR(32) NOT NULL,
                source_id BIGINT NOT NULL,
                source_version INTEGER NOT NULL DEFAULT 1,
                scenario_code VARCHAR(64) NOT NULL,
                accounting_date DATETIME NOT NULL,
                amount_minor INTEGER NOT NULL,
                currency VARCHAR(3) NOT NULL DEFAULT 'EUR',
                idempotency_key VARCHAR(255) NOT NULL,
                status VARCHAR(32) NOT NULL DEFAULT 'pending',
                payload_json JSON NOT NULL DEFAULT '{}',
                created_by VARCHAR(64) NOT NULL DEFAULT 'system',
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT accounting_events_event_type_check CHECK (
                    event_type IN (
                        'employee_reimbursement_recognition',
                        'employee_reimbursement_settlement',
                        'expense_recognition',
                        'supplier_settlement',
                        'revenue_recognition',
                        'customer_collection',
                        'reversal_or_adjustment',
                        'period_close'
                    )
                ),
                CONSTRAINT accounting_events_source_type_check CHECK (
                    source_type IN (
                        'approval_ticket',
                        'bank_transaction',
                        'manual_adjustment',
                        'close_run'
                    )
                )
            )
            """
        )
        connection.exec_driver_sql(
            """
            INSERT INTO accounting_events (
                event_id,
                company_id,
                event_type,
                source_type,
                source_id,
                source_version,
                scenario_code,
                accounting_date,
                amount_minor,
                currency,
                idempotency_key,
                status,
                payload_json,
                created_by
            ) VALUES (
                'event_folded_settlement_1',
                'company_demo',
                'employee_reimbursement_settlement',
                'bank_transaction',
                42,
                1,
                'employee_reimbursement_settlement',
                CURRENT_TIMESTAMP,
                4200,
                'EUR',
                'settlement:company_demo:folded:1',
                'posted',
                '{"allocation_group_id":"allocation-group-source-identity-1","bank_transaction_ids":["txn_42"],"ticket_ids":["approval_42"]}',
                'system'
            )
            """
        )
    engine.dispose()

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    with upgraded_engine.begin() as connection:
        folded_row = connection.exec_driver_sql(
            """
            SELECT source_type, source_id
              FROM accounting_events
             WHERE event_id = 'event_folded_settlement_1'
            """
        ).one()
        assert folded_row == ("allocation_group", "allocation-group-source-identity-1")

        for source_type in EXPECTED_ACCOUNTING_EVENT_SOURCE_TYPES:
            connection.exec_driver_sql(
                """
                INSERT INTO accounting_events (
                    event_id,
                    company_id,
                    event_type,
                    source_type,
                    source_id,
                    source_version,
                    scenario_code,
                    accounting_date,
                    amount_minor,
                    currency,
                    idempotency_key,
                    status,
                    payload_json,
                    created_by
                ) VALUES (?, 'company_demo', 'expense_recognition', ?, ?, 1,
                    'expense_recognition', CURRENT_TIMESTAMP, 100, 'EUR', ?,
                    'drafted', '{}', 'system')
                """,
                (
                    f"event_source_type_{source_type}",
                    source_type,
                    f"source-id-{source_type}",
                    f"expense_recognition:company_demo:{source_type}:1",
                ),
            )

        with pytest.raises(IntegrityError):
            connection.exec_driver_sql(
                """
                INSERT INTO accounting_events (
                    event_id,
                    company_id,
                    event_type,
                    source_type,
                    source_id,
                    source_version,
                    scenario_code,
                    accounting_date,
                    amount_minor,
                    currency,
                    idempotency_key,
                    status,
                    payload_json,
                    created_by
                ) VALUES (
                    'event_unknown_source_type_1',
                    'company_demo',
                    'expense_recognition',
                    'chat_message',
                    'chat_1',
                    1,
                    'expense_recognition',
                    CURRENT_TIMESTAMP,
                    100,
                    'EUR',
                    'expense_recognition:company_demo:chat:1',
                    'drafted',
                    '{}',
                    'system'
                )
                """
            )
    upgraded_engine.dispose()


@pytest.mark.skipif(
    not (PROJECT_ROOT / "docs/sql").exists(),
    reason="SQL reference docs are not present in this checkout",
)
def test_accounting_event_source_identity_sql_scripts_stay_in_sync() -> None:
    """
    测试说明：
    测试场景标识：
    test_accounting_event_source_identity_sql_scripts_stay_in_sync
    Alembic、schema mirror 和初始化 SQL 必须保持同一 source identity 口径。
    这里直接守住两个会被人工执行的 SQL 脚本，避免 init 出来的库仍把
    `source_id` 当 BIGINT 或漏掉 `approval_voucher/allocation_group`。
    """

    ddl_sql = (
        PROJECT_ROOT
        / "docs/sql/11-approval-general-ledger-reporting/02_ddl_general_ledger_core.sql"
    ).read_text(encoding="utf-8")
    init_sql = (PROJECT_ROOT / "docs/sql/financedemo_db_init.sql").read_text(encoding="utf-8")

    assert "source_id VARCHAR(64) NOT NULL" in ddl_sql
    assert '"source_id" varchar(64)' in init_sql
    for source_type in EXPECTED_ACCOUNTING_EVENT_SOURCE_TYPES:
        assert source_type in ddl_sql
        assert source_type in init_sql
