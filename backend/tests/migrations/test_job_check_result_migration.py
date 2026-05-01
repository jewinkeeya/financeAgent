from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_CONFIG_PATH = REPO_ROOT / "alembic.ini"


def _build_alembic_config(database_url: str) -> Config:
    config = Config(str(ALEMBIC_CONFIG_PATH))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def _insert_company_and_job(connection) -> None:
    # 迁移约束测试必须先插入一条真实 job，确保 checker result
    # 不是孤立表验证，而是守住 PRD 4.9 中 `job_id` 指向主任务记录的边界。
    connection.exec_driver_sql(
        "INSERT INTO companies (id, name, country_code) "
        "VALUES ('company_demo', 'Demo Company', 'FR')"
    )
    connection.exec_driver_sql(
        """
        INSERT INTO jobs (
            id,
            company_id,
            job_type,
            source_channel,
            initiator_id,
            business_ref_type,
            business_ref_id,
            task_state,
            verification_status,
            dedupe_key,
            job_version
        ) VALUES (
            'job_check_1',
            'company_demo',
            'benchmark_eval',
            'system',
            'system_benchmark_runner',
            'benchmark_suite',
            'ocr_prompt',
            'succeeded',
            'pending',
            'benchmark_eval:ocr_prompt:active',
            2
        )
        """
    )


def _insert_valid_check_result(connection, *, result_id: str = "check_1") -> None:
    connection.exec_driver_sql(
        """
        INSERT INTO job_check_results (
            id,
            job_id,
            checker_name,
            status,
            reason_code,
            summary,
            details_json,
            checked_version,
            rule_version,
            checked_at
        ) VALUES (
            :id,
            'job_check_1',
            'benchmark_eval_checker',
            'WARN',
            'regression_detected',
            'Benchmark completed with warning',
            '{"suite": "ocr_prompt"}',
            2,
            'benchmark_rules_v1',
            '2026-04-16 12:00:00'
        )
        """,
        {"id": result_id},
    )


def test_job_check_result_migration_upgrades_and_downgrades_on_sqlite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_job_check_result_migration_upgrades_and_downgrades_on_sqlite
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'job_check_result.db'}"
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    config = _build_alembic_config(database_url)

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    inspector = inspect(upgraded_engine)
    tables = set(inspector.get_table_names())
    assert "job_check_results" in tables
    assert {"jobs", "notifications", "notification_logs"}.issubset(tables)

    columns = {column["name"] for column in inspector.get_columns("job_check_results")}
    assert {
        "id",
        "job_id",
        "checker_name",
        "status",
        "reason_code",
        "summary",
        "details_json",
        "checked_version",
        "rule_version",
        "checked_at",
        "created_at",
    }.issubset(columns)

    index_names = {index["name"] for index in inspector.get_indexes("job_check_results")}
    assert {
        "ix_job_check_results_job_version_checked_at",
        "ix_job_check_results_checker_status",
        "ix_job_check_results_reason_code",
    }.issubset(index_names)
    upgraded_engine.dispose()

    command.downgrade(config, "20260416_0014")

    downgraded_engine = create_engine(database_url)
    downgraded_tables = set(inspect(downgraded_engine).get_table_names())
    assert "job_check_results" not in downgraded_tables
    assert {"jobs", "notifications", "notification_logs"}.issubset(downgraded_tables)
    downgraded_engine.dispose()


def test_job_check_result_migration_rejects_untrusted_checker_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_job_check_result_migration_rejects_untrusted_checker_rows
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'job_check_result_constraints.db'}"
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    config = _build_alembic_config(database_url)
    command.upgrade(config, "heads")

    engine = create_engine(database_url)
    with engine.begin() as connection:
        _insert_company_and_job(connection)
        _insert_valid_check_result(connection)

        with pytest.raises(IntegrityError):
            _insert_valid_check_result(connection, result_id="check_duplicate")
            connection.exec_driver_sql(
                "UPDATE job_check_results SET status = 'pending' WHERE id = 'check_duplicate'"
            )

        with pytest.raises(IntegrityError):
            connection.exec_driver_sql(
                "UPDATE job_check_results SET status = 'FAIL', reason_code = '   ' "
                "WHERE id = 'check_1'"
            )

        with pytest.raises(IntegrityError):
            connection.exec_driver_sql(
                "UPDATE job_check_results SET checked_version = 0 WHERE id = 'check_1'"
            )
    engine.dispose()
