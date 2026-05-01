from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

TASK_AUDIT_TABLES = {
    "jobs",
    "job_items",
    "work_items",
    "notifications",
    "notification_logs",
    "audit_logs",
}

EXPECTED_JOB_COLUMNS = {
    "id",
    "company_id",
    "job_type",
    "source_channel",
    "initiator_id",
    "required_actor_role",
    "required_actor_ref",
    "business_ref_type",
    "business_ref_id",
    "task_state",
    "verification_status",
    "dedupe_key",
    "job_version",
    "latest_message",
    "deadline_at",
    "expire_at",
    "attempt_count",
    "max_attempts",
    "retryable",
    "cancel_requested",
    "cancel_requested_by",
    "superseded_by_job_id",
    "timeout_reason",
    "failure_reason",
    "expired_reason",
    "current_job_item_id",
    "started_at",
    "finished_at",
    "created_at",
    "updated_at",
}

EXPECTED_NOTIFICATION_COLUMNS = {
    "id",
    "company_id",
    "job_id",
    "recipient_id",
    "channel",
    "event_type",
    "job_type",
    "task_state",
    "object_type",
    "object_id",
    "summary",
    "required_actor_role",
    "next_action",
    "deeplink_url",
    "deadline_at",
    "message_version",
    "dedupe_key",
    "created_at",
}

EXPECTED_AUDIT_LOG_COLUMNS = {
    "id",
    "company_id",
    "actor_id",
    "actor_role",
    "action",
    "object_type",
    "object_id",
    "request_source",
    "job_id",
    "reason",
    "created_at",
}

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_CONFIG_PATH = REPO_ROOT / "alembic.ini"


def _build_alembic_config(database_url: str) -> Config:
    config = Config(str(ALEMBIC_CONFIG_PATH))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def test_task_audit_migration_upgrades_and_downgrades_on_sqlite(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_task_audit_migration_upgrades_and_downgrades_on_sqlite
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = f"sqlite:///{tmp_path / 'task_audit.db'}"
    config = _build_alembic_config(database_url)

    command.upgrade(config, "heads")

    upgraded_engine = create_engine(database_url)
    inspector = inspect(upgraded_engine)
    upgraded_tables = set(inspector.get_table_names())
    assert TASK_AUDIT_TABLES.issubset(upgraded_tables)

    job_columns = {column["name"] for column in inspector.get_columns("jobs")}
    assert EXPECTED_JOB_COLUMNS.issubset(job_columns)

    notification_columns = {column["name"] for column in inspector.get_columns("notifications")}
    assert EXPECTED_NOTIFICATION_COLUMNS.issubset(notification_columns)

    audit_log_columns = {column["name"] for column in inspector.get_columns("audit_logs")}
    assert EXPECTED_AUDIT_LOG_COLUMNS.issubset(audit_log_columns)
    upgraded_engine.dispose()

    command.downgrade(config, "20260411_0002")

    downgraded_engine = create_engine(database_url)
    downgraded_tables = set(inspect(downgraded_engine).get_table_names())
    assert not TASK_AUDIT_TABLES.intersection(downgraded_tables)
    downgraded_engine.dispose()
