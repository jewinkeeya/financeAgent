from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, select

from keeya_api.infra.task_notification_store import insert_task_notification
from keeya_teams_bot.delivery import (
    TeamsNotificationSendError,
    deliver_pending_team_bot_notifications,
)
from migrations.schema import (
    companies,
    jobs,
    metadata,
    notification_logs,
    teams_user_bindings,
    users,
)

NOW = datetime(2026, 4, 16, 12, 0, tzinfo=UTC)


class FakeTeamsSender:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[dict[str, object]] = []

    def send_notification(
        self,
        *,
        service_url: str,
        conversation_id: str,
        bot_id: str | None,
        card: dict[str, object],
    ) -> None:
        if self.fail:
            raise TeamsNotificationSendError("sender unavailable")
        self.sent.append(
            {
                "service_url": service_url,
                "conversation_id": conversation_id,
                "bot_id": bot_id,
                "card": card,
            }
        )


def _bootstrap_database(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'teams_delivery.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert().values(
                id="user_employee_1",
                email="employee@example.com",
                name="Employee One",
            )
        )
        connection.execute(
            jobs.insert().values(
                id="job_team_1",
                company_id="company_demo",
                job_type="invoice_ocr",
                source_channel="team_bot",
                initiator_id="user_employee_1",
                business_ref_type="source_file",
                business_ref_id="file_team_1",
                task_state="requires_user_action",
                verification_status="WARN",
                dedupe_key="invoice_ocr:file_team_1",
                job_version=1,
                latest_message="Review invoice OCR result",
            )
        )
    engine.dispose()
    return database_url


def _insert_binding(
    connection,
    *,
    conversation_reference: dict[str, Any] | None = None,
) -> None:
    connection.execute(
        teams_user_bindings.insert().values(
            id="binding_company_demo_employee",
            company_id="company_demo",
            user_id="user_employee_1",
            teams_user_id="teams-user-1",
            teams_tenant_id="tenant-1",
            teams_object_id="teams-user-1",
            teams_conversation_id="conversation-1",
            teams_user_name="Employee One",
            conversation_reference=conversation_reference,
            binding_status="active",
            matched_by="tid_oid",
        )
    )


def _insert_team_notification(connection) -> str:
    inserted = insert_task_notification(
        connection,
        job_id="job_team_1",
        company_id="company_demo",
        recipient_id="user_employee_1",
        channel="team_bot",
        event_type="requires_user_action",
        job_type="invoice_ocr",
        task_state="requires_user_action",
        object_type="source_file",
        object_id="file_team_1",
        summary="Review invoice OCR result",
        required_actor_role="employee",
        next_action="confirm_fields",
        deeplink_url="/tasks/job_team_1",
        deadline_at=None,
        created_at=NOW,
    )
    assert inserted is not None
    return inserted.notification_id


def _log_rows(connection) -> list[dict[str, object]]:
    rows = connection.execute(
        select(notification_logs).order_by(notification_logs.c.created_at)
    ).mappings().all()
    return [dict(row) for row in rows]


def test_deliver_pending_team_bot_notification_sends_card_and_records_sent_log(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_deliver_pending_team_bot_notification_sends_card_and_records_sent_log
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_database(tmp_path)
    sender = FakeTeamsSender()
    engine = create_engine(database_url)
    with engine.begin() as connection:
        _insert_binding(
            connection,
            conversation_reference={
                "service_url": "https://service.example.com",
                "conversation_id": "conversation-1",
                "bot_id": "bot-1",
            },
        )
        notification_id = _insert_team_notification(connection)

        result = deliver_pending_team_bot_notifications(
            connection,
            sender=sender,
            now=NOW,
        )

        rows = _log_rows(connection)
        assert result.scanned_count == 1
        assert result.sent_count == 1
        assert result.failed_count == 0
        assert len(sender.sent) == 1
        assert sender.sent[0]["service_url"] == "https://service.example.com"
        assert sender.sent[0]["conversation_id"] == "conversation-1"
        assert sender.sent[0]["bot_id"] == "bot-1"
        assert sender.sent[0]["card"] == {
            "title": "Review invoice OCR result",
            "deeplink_url": f"/teams/tasks/{notification_id}",
            "type": "notification",
        }
        assert [row["delivery_status"] for row in rows] == ["logged", "sent"]
        assert rows[-1]["notification_id"] == notification_id
        assert rows[-1]["error_code"] is None
    engine.dispose()


def test_delivery_skips_notification_that_already_has_sent_log(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_delivery_skips_notification_that_already_has_sent_log
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_database(tmp_path)
    sender = FakeTeamsSender()
    engine = create_engine(database_url)
    with engine.begin() as connection:
        _insert_binding(
            connection,
            conversation_reference={
                "service_url": "https://service.example.com",
                "conversation_id": "conversation-1",
                "bot_id": "bot-1",
            },
        )
        notification_id = _insert_team_notification(connection)
        connection.execute(
            notification_logs.insert().values(
                id="log_sent_existing",
                notification_id=notification_id,
                delivery_status="sent",
                dedupe_key="existing_sent",
                delivery_attempt=2,
                delivered_at=NOW,
                created_at=NOW,
            )
        )

        result = deliver_pending_team_bot_notifications(
            connection,
            sender=sender,
            now=NOW,
        )

        assert result.scanned_count == 0
        assert result.sent_count == 0
        assert sender.sent == []
        assert [row["delivery_status"] for row in _log_rows(connection)] == ["logged", "sent"]
    engine.dispose()


def test_delivery_records_failed_log_when_binding_lacks_conversation_reference(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_delivery_records_failed_log_when_binding_lacks_conversation_reference
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_database(tmp_path)
    sender = FakeTeamsSender()
    engine = create_engine(database_url)
    with engine.begin() as connection:
        _insert_binding(connection, conversation_reference=None)
        notification_id = _insert_team_notification(connection)

        result = deliver_pending_team_bot_notifications(
            connection,
            sender=sender,
            now=NOW,
        )

        rows = _log_rows(connection)
        assert result.scanned_count == 1
        assert result.sent_count == 0
        assert result.failed_count == 1
        assert sender.sent == []
        assert rows[-1]["notification_id"] == notification_id
        assert rows[-1]["delivery_status"] == "failed"
        assert rows[-1]["error_code"] == "teams_conversation_reference_missing"
    engine.dispose()


def test_delivery_records_failed_log_when_sender_raises(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_delivery_records_failed_log_when_sender_raises
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_database(tmp_path)
    sender = FakeTeamsSender(fail=True)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        _insert_binding(
            connection,
            conversation_reference={
                "service_url": "https://service.example.com",
                "conversation_id": "conversation-1",
                "bot_id": "bot-1",
            },
        )
        notification_id = _insert_team_notification(connection)

        result = deliver_pending_team_bot_notifications(
            connection,
            sender=sender,
            now=NOW,
        )

        rows = _log_rows(connection)
        assert result.scanned_count == 1
        assert result.sent_count == 0
        assert result.failed_count == 1
        assert rows[-1]["notification_id"] == notification_id
        assert rows[-1]["delivery_status"] == "failed"
        assert rows[-1]["error_code"] == "teams_send_failed"
    engine.dispose()
