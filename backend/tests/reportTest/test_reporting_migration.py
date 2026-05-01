from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError

REPORTING_TABLES = {
    "report_artifacts",
    "report_snapshots",
    "report_versions",
    "report_files",
}

EXPECTED_REPORT_ARTIFACT_COLUMNS = {
    "report_type",
    "period_key",
    "period_from",
    "period_to",
    "requested_template",
    "template_used",
    "report_family",
    "strict_mode",
    "source_mode",
    "source_version",
    "trace_version",
    "version_no",
    "verification_status",
    "snapshot_json",
    "warnings_json",
    "errors_json",
    "disclaimer_text",
    "trace_refs_json",
    "export_metadata_json",
    "generated_at",
}

EXPECTED_REPORT_SNAPSHOT_COLUMNS = {
    "snapshot_id",
    "company_id",
    "period_start",
    "period_end",
    "report_family",
    "input_digest",
    "tx_count",
    "created_at",
}

EXPECTED_REPORT_VERSION_COLUMNS = {
    "id",
    "artifact_id",
    "version_no",
    "snapshot_id",
    "rule_version",
    "engine_version",
    "status",
    "created_at",
    "created_by",
}

EXPECTED_REPORT_FILE_COLUMNS = {
    "version_id",
    "file_type",
    "file_path",
    "file_hash",
    "file_size",
}

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_CONFIG_PATH = REPO_ROOT / "alembic.ini"


def _build_alembic_config(database_url: str) -> Config:
    config = Config(str(ALEMBIC_CONFIG_PATH))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_reporting_migration_upgrades_downgrades_and_reupgrades_on_sqlite(tmp_path: Path) -> None:
    """报表正式产物表必须支持 upgrade -> downgrade -> re-upgrade。

    这样并行 executor 在拉最新代码后，仍能安全验证回滚边界。
    """

    database_url = f"sqlite:///{tmp_path / 'reporting.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    inspector = inspect(upgraded_engine)
    upgraded_tables = set(inspector.get_table_names())
    assert REPORTING_TABLES.issubset(upgraded_tables)

    report_artifact_columns = {
        column["name"] for column in inspector.get_columns("report_artifacts")
    }
    assert EXPECTED_REPORT_ARTIFACT_COLUMNS.issubset(report_artifact_columns)

    report_snapshot_columns = {
        column["name"] for column in inspector.get_columns("report_snapshots")
    }
    assert EXPECTED_REPORT_SNAPSHOT_COLUMNS.issubset(report_snapshot_columns)

    report_version_columns = {
        column["name"] for column in inspector.get_columns("report_versions")
    }
    assert EXPECTED_REPORT_VERSION_COLUMNS.issubset(report_version_columns)

    report_file_columns = {
        column["name"] for column in inspector.get_columns("report_files")
    }
    assert EXPECTED_REPORT_FILE_COLUMNS.issubset(report_file_columns)
    upgraded_engine.dispose()

    command.downgrade(config, "20260415_0009")

    downgraded_engine = create_engine(database_url)
    downgraded_inspector = inspect(downgraded_engine)
    downgraded_tables = set(downgraded_inspector.get_table_names())
    assert not REPORTING_TABLES.intersection(downgraded_tables)
    assert "company_accounting_profiles" in downgraded_tables
    downgraded_engine.dispose()

    command.upgrade(config, "heads")
    reupgraded_engine = create_engine(database_url)
    reupgraded_inspector = inspect(reupgraded_engine)
    assert "report_artifacts" in set(reupgraded_inspector.get_table_names())
    reupgraded_engine.dispose()


def test_reporting_migration_rejects_duplicate_report_versions(tmp_path: Path) -> None:
    """同一 company/report_type/period/version 只能有一个正式快照。

    否则 artifact 真相源会失去幂等边界，历史版本也无法稳定回放。
    """

    database_url = f"sqlite:///{tmp_path / 'reporting_constraints.db'}"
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
            INSERT INTO report_artifacts (
                id,
                company_id,
                report_type,
                period_key,
                period_from,
                period_to,
                template_used,
                report_family,
                strict_mode,
                source_mode,
                source_version,
                trace_version,
                version_no,
                verification_status,
                snapshot_json,
                warnings_json,
                errors_json,
                trace_refs_json,
                export_metadata_json
            ) VALUES (
                'artifact_1',
                'company_demo',
                'pnl',
                '2025Q1',
                '2025-01-01',
                '2025-03-31',
                'abrege',
                'operating',
                0,
                'ledger_account_balances',
                'ledger-v1',
                1,
                1,
                'WARN',
                '{}',
                '[]',
                '[]',
                '[]',
                '[]'
            )
            """
        )

        with pytest.raises(IntegrityError):
            connection.exec_driver_sql(
                """
                INSERT INTO report_artifacts (
                    id,
                    company_id,
                    report_type,
                    period_key,
                    period_from,
                    period_to,
                    template_used,
                    report_family,
                    strict_mode,
                    source_mode,
                    source_version,
                    trace_version,
                    version_no,
                    verification_status,
                    snapshot_json,
                    warnings_json,
                    errors_json,
                    trace_refs_json,
                    export_metadata_json
                ) VALUES (
                    'artifact_2',
                    'company_demo',
                    'pnl',
                    '2025Q1',
                    '2025-01-01',
                    '2025-03-31',
                    'abrege',
                    'operating',
                    0,
                    'ledger_account_balances',
                    'ledger-v2',
                    1,
                    1,
                    'PASS',
                    '{}',
                    '[]',
                    '[]',
                    '[]',
                    '[]'
                )
                """
            )

    engine.dispose()
