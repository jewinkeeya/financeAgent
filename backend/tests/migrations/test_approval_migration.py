from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

APPROVAL_TABLES = {
    "approval_tickets",
    "approval_action_logs",
    "approval_rule_hits",
}

EXPECTED_APPROVAL_TICKET_COLUMNS = {
    "id",
    "company_id",
    "ticket_type",
    "source_doc_id",
    "status",
    "current_node",
    "applicant_id",
    "amount_minor",
    "currency",
    "source_channel",
    "evidence_source_file_ids",
    "matched_transaction_id",
    "reconciliation_status",
    "match_score",
    "match_source",
    "manual_payment_ref",
    "created_at",
    "updated_at",
}

EXPECTED_APPROVAL_ACTION_LOG_COLUMNS = {
    "id",
    "company_id",
    "ticket_id",
    "node_code",
    "approver_id",
    "action",
    "comment",
    "acted_at",
}

EXPECTED_APPROVAL_RULE_HIT_COLUMNS = {
    "id",
    "company_id",
    "ticket_id",
    "rule_code",
    "hit_result",
    "reason",
    "snapshot_json",
    "created_at",
}

EXPECTED_APPROVAL_DETAIL_INDEXES = {
    "approval_action_logs": {
        "ix_approval_action_logs_company_ticket_acted_id",
    },
    "approval_rule_hits": {
        "ix_approval_rule_hits_company_ticket_created_id",
    },
}

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_CONFIG_PATH = REPO_ROOT / "alembic.ini"


def _build_alembic_config(database_url: str) -> Config:
    config = Config(str(ALEMBIC_CONFIG_PATH))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_approval_migration_upgrades_and_downgrades_on_sqlite(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_approval_migration_upgrades_and_downgrades_on_sqlite
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'approval_foundation.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    inspector = inspect(upgraded_engine)
    upgraded_tables = set(inspector.get_table_names())
    assert APPROVAL_TABLES.issubset(upgraded_tables)

    approval_ticket_columns = {
        column["name"] for column in inspector.get_columns("approval_tickets")
    }
    assert EXPECTED_APPROVAL_TICKET_COLUMNS.issubset(approval_ticket_columns)

    approval_action_log_columns = {
        column["name"] for column in inspector.get_columns("approval_action_logs")
    }
    assert EXPECTED_APPROVAL_ACTION_LOG_COLUMNS.issubset(approval_action_log_columns)

    approval_rule_hit_columns = {
        column["name"] for column in inspector.get_columns("approval_rule_hits")
    }
    assert EXPECTED_APPROVAL_RULE_HIT_COLUMNS.issubset(approval_rule_hit_columns)
    for table_name, expected_indexes in EXPECTED_APPROVAL_DETAIL_INDEXES.items():
        actual_indexes = {index["name"] for index in inspector.get_indexes(table_name)}
        assert expected_indexes.issubset(actual_indexes)
    upgraded_engine.dispose()

    command.downgrade(config, "20260411_0003")

    downgraded_engine = create_engine(database_url)
    downgraded_tables = set(inspect(downgraded_engine).get_table_names())
    assert not APPROVAL_TABLES.intersection(downgraded_tables)
    downgraded_engine.dispose()
