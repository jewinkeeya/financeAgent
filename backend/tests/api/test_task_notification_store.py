from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, func, select

from keeya_api.application.notification_deadline_reminder import (
    build_deadline_reminder_dedupe_key,
)
from keeya_api.infra.task_notification_store import (
    append_task_notification_delivery_log,
    build_task_notification_dedupe_key,
    insert_task_notification,
    load_latest_task_notification_delivery_log,
    next_task_message_version,
)
from migrations.schema import companies, jobs, metadata, notification_logs, notifications

NOW = datetime(2026, 4, 16, 12, 0, tzinfo=UTC)


def _bootstrap_database(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'task_notification_store.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            jobs.insert().values(
                id="job_msg_1",
                company_id="company_demo",
                job_type="invoice_ocr",
                source_channel="desktop",
                initiator_id="user_finance_1",
                business_ref_type="source_file",
                business_ref_id="file_1",
                task_state="requires_user_action",
                verification_status="WARN",
                dedupe_key="invoice_ocr:file_1",
                job_version=1,
                latest_message="Review required",
            )
        )
    engine.dispose()
    return database_url


def _insert_default_notification(
    connection,
    *,
    event_type: str = "requires_user_action",
    message_version: int | None = None,
    dedupe_key: str | None = None,
    delivery_status: str = "logged",
    delivered_at: datetime | None = NOW,
):
    return insert_task_notification(
        connection,
        job_id="job_msg_1",
        company_id="company_demo",
        recipient_id="user_finance_1",
        channel="desktop",
        event_type=event_type,
        job_type="invoice_ocr",
        task_state="requires_user_action",
        object_type="source_file",
        object_id="file_1",
        summary=f"{event_type} summary",
        required_actor_role="finance",
        next_action="confirm_fields",
        deeplink_url="/tasks/job_msg_1",
        deadline_at=None,
        created_at=NOW,
        message_version=message_version,
        dedupe_key=dedupe_key,
        delivery_status=delivery_status,
        delivered_at=delivered_at,
    )


def test_insert_task_notification_auto_increments_versions_and_logs_once(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_insert_task_notification_auto_increments_versions_and_logs_once
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_database(tmp_path)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        first = _insert_default_notification(connection)
        second = _insert_default_notification(connection, event_type="completed")

        rows = connection.execute(
            select(notifications).order_by(notifications.c.message_version)
        ).mappings().all()
        log_rows = connection.execute(
            select(notification_logs).order_by(notification_logs.c.created_at)
        ).mappings().all()

        assert first is not None
        assert second is not None
        assert [row["message_version"] for row in rows] == [1, 2]
        assert rows[0]["dedupe_key"] == "job_msg_1:requires_user_action:user_finance_1:desktop:1"
        assert rows[1]["dedupe_key"] == "job_msg_1:completed:user_finance_1:desktop:2"
        assert [row["notification_id"] for row in log_rows] == [
            first.notification_id,
            second.notification_id,
        ]
        assert [row["delivery_status"] for row in log_rows] == ["logged", "logged"]
    engine.dispose()


def test_explicit_reminder_version_does_not_bump_current_business_message_round(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_explicit_reminder_version_does_not_bump_current_business_message_round
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_database(tmp_path)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        _insert_default_notification(connection)
        reminder_key = build_deadline_reminder_dedupe_key(
            job_id="job_msg_1",
            recipient_id="user_finance_1",
            channel="desktop",
            message_version=1,
            reminder_point="24h",
        )
        reminder = _insert_default_notification(
            connection,
            event_type="deadline_reminder",
            message_version=1,
            dedupe_key=reminder_key,
        )

        assert reminder is not None
        assert reminder.message_version == 1
        assert next_task_message_version(connection, "job_msg_1") == 2

        follow_up = _insert_default_notification(connection, event_type="completed")
        rows = connection.execute(
            select(notifications).order_by(
                notifications.c.message_version,
                notifications.c.event_type,
            )
        ).mappings().all()

        assert follow_up is not None
        assert follow_up.message_version == 2
        assert [row["message_version"] for row in rows] == [1, 1, 2]
        assert reminder.dedupe_key == (
            "job_msg_1:deadline_reminder:1:user_finance_1:desktop:24h"
        )
    engine.dispose()


def test_duplicate_with_return_none_does_not_write_a_second_delivery_log(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_duplicate_with_return_none_does_not_write_a_second_delivery_log
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_database(tmp_path)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        first = _insert_default_notification(connection, dedupe_key="stable-key")
        duplicate = insert_task_notification(
            connection,
            job_id="job_msg_1",
            company_id="company_demo",
            recipient_id="user_finance_1",
            channel="desktop",
            event_type="requires_user_action",
            job_type="invoice_ocr",
            task_state="requires_user_action",
            object_type="source_file",
            object_id="file_1",
            summary="duplicate summary",
            required_actor_role="finance",
            next_action="confirm_fields",
            deeplink_url="/tasks/job_msg_1",
            deadline_at=None,
            created_at=NOW,
            message_version=1,
            dedupe_key="stable-key",
            on_conflict="return_none",
        )

        notification_count = connection.execute(
            select(func.count()).select_from(notifications)
        ).scalar_one()
        log_count = connection.execute(
            select(func.count()).select_from(notification_logs)
        ).scalar_one()

        assert first is not None
        assert duplicate is None
        assert notification_count == 1
        assert log_count == 1
    engine.dispose()


def test_recovered_insert_uses_recovered_status_and_null_delivered_at(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recovered_insert_uses_recovered_status_and_null_delivered_at
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_database(tmp_path)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        inserted = _insert_default_notification(
            connection,
            event_type="completed",
            delivery_status="recovered",
            delivered_at=None,
        )

        log_row = connection.execute(select(notification_logs)).mappings().one()

        assert inserted is not None
        assert inserted.message_version == 1
        assert log_row["delivery_status"] == "recovered"
        assert log_row["delivered_at"] is None
    engine.dispose()


def test_duplicate_with_return_existing_reuses_existing_notification_without_extra_log(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_duplicate_with_return_existing_reuses_existing_notification_without_extra_log
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_database(tmp_path)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        existing = _insert_default_notification(connection)
        duplicate = insert_task_notification(
            connection,
            job_id="job_msg_1",
            company_id="company_demo",
            recipient_id="user_finance_1",
            channel="desktop",
            event_type="requires_user_action",
            job_type="invoice_ocr",
            task_state="requires_user_action",
            object_type="source_file",
            object_id="file_1",
            summary="duplicate summary",
            required_actor_role="finance",
            next_action="confirm_fields",
            deeplink_url="/tasks/job_msg_1",
            deadline_at=None,
            created_at=NOW,
            message_version=1,
            dedupe_key=build_task_notification_dedupe_key(
                job_id="job_msg_1",
                event_type="requires_user_action",
                recipient_id="user_finance_1",
                channel="desktop",
                message_version=1,
            ),
            on_conflict="return_existing",
        )

        log_count = connection.execute(
            select(func.count()).select_from(notification_logs)
        ).scalar_one()

        assert existing is not None
        assert duplicate is not None
        assert duplicate.notification_id == existing.notification_id
        assert duplicate.summary == "requires_user_action summary"
        assert log_count == 1
    engine.dispose()


def test_append_task_notification_delivery_log_tracks_retry_attempt_and_error_code(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_append_task_notification_delivery_log_tracks_retry_attempt_and_error_code
    守护通知投递失败后的同 dedupe_key 重试留痕；审批结果通知依赖这里记录
    retry attempt 与结构化 error_code，不能在恢复重放时写成一条全新的通知。
    """
    database_url = _bootstrap_database(tmp_path)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        inserted = _insert_default_notification(
            connection,
            delivery_status="failed",
            delivered_at=None,
        )
        assert inserted is not None

        retry_log = append_task_notification_delivery_log(
            connection,
            notification_id=inserted.notification_id,
            dedupe_key=inserted.dedupe_key,
            delivery_status="sent",
            delivered_at=NOW,
            error_code=None,
            created_at=NOW,
        )
        latest_log = load_latest_task_notification_delivery_log(
            connection,
            dedupe_key=inserted.dedupe_key,
        )
        rows = connection.execute(
            select(notification_logs).order_by(notification_logs.c.delivery_attempt)
        ).mappings().all()

        assert retry_log.delivery_attempt == 2
        assert latest_log is not None
        assert latest_log.delivery_status == "sent"
        assert [row["delivery_status"] for row in rows] == ["failed", "sent"]
        assert [row["delivery_attempt"] for row in rows] == [1, 2]
    engine.dispose()
