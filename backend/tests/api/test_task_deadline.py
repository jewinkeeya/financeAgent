from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier, Thread

import pytest
from sqlalchemy import create_engine, func, select

from keeya_api.infra.database import reset_engine_cache
from migrations.schema import (
    audit_logs,
    companies,
    job_items,
    jobs,
    metadata,
    notification_logs,
    notifications,
    users,
    work_items,
)

NOW = datetime(2026, 4, 18, 12, 0, tzinfo=UTC)


def _bootstrap_task_deadline_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'task_deadline.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
            ],
        )
    engine.dispose()
    return database_url


def _seed_deadline_job(
    database_url: str,
    *,
    job_id: str,
    task_state: str,
    deadline_at: datetime | None,
    expire_at: datetime | None = None,
    notification_summary: str | None = "existing task summary",
    latest_message: str | None = "job latest message summary",
) -> None:
    engine = create_engine(database_url)
    current_item_id = f"{job_id}-current-item"
    created_at = datetime(2026, 4, 18, 8, 0, tzinfo=UTC)
    try:
        with engine.begin() as connection:
            connection.execute(
                jobs.insert().values(
                    id=job_id,
                    company_id="company_demo",
                    job_type="invoice_ocr",
                    source_channel="desktop",
                    initiator_id="user_finance_1",
                    required_actor_role="finance",
                    required_actor_ref="user_finance_1",
                    business_ref_type="source_file",
                    business_ref_id=f"{job_id}-source-file",
                    task_state=task_state,
                    verification_status="pending",
                    dedupe_key=f"company_demo:invoice_ocr:{job_id}",
                    job_version=1,
                    latest_message=latest_message,
                    deadline_at=deadline_at,
                    expire_at=expire_at,
                    current_job_item_id=current_item_id,
                    created_at=created_at,
                    updated_at=created_at,
                )
            )
            connection.execute(
                job_items.insert().values(
                    id=current_item_id,
                    job_id=job_id,
                    item_key="parse_document",
                    seq_no=1,
                    task_state=task_state,
                    job_version=1,
                    blocked_action_type="confirm_fields",
                    action_token="action-token",
                    action_expires_at=deadline_at,
                    resume_target="persist_result",
                    lease_owner="worker-1",
                    lease_expires_at=deadline_at,
                    heartbeat_at=created_at,
                    created_at=created_at,
                    updated_at=created_at,
                )
            )
            connection.execute(
                work_items.insert().values(
                    id=f"{job_id}-work-item",
                    company_id="company_demo",
                    job_id=job_id,
                    object_type="source_file",
                    object_id=f"{job_id}-source-file",
                    shell_state="inbox",
                    business_state="pending_user_action",
                    required_action_type="confirm_fields",
                    assignee_user_id="user_finance_1",
                    assignee_role="finance",
                    summary=notification_summary or latest_message,
                    deeplink_url=f"keeya://tasks/{job_id}",
                    deadline_at=deadline_at,
                    created_at=created_at,
                    updated_at=created_at,
                )
            )
            if notification_summary is not None:
                connection.execute(
                    notifications.insert().values(
                        id=f"{job_id}-accepted-notification",
                        company_id="company_demo",
                        job_id=job_id,
                        recipient_id="user_finance_1",
                        channel="desktop",
                        event_type="accepted",
                        job_type="invoice_ocr",
                        task_state=task_state,
                        object_type="source_file",
                        object_id=f"{job_id}-source-file",
                        summary=notification_summary,
                        required_actor_role="finance",
                        next_action="confirm_fields",
                        deeplink_url=f"keeya://tasks/{job_id}",
                        deadline_at=deadline_at,
                        message_version=1,
                        dedupe_key=f"{job_id}:accepted:user_finance_1:desktop:1",
                        created_at=created_at,
                    )
                )
                connection.execute(
                    notification_logs.insert().values(
                        id=f"{job_id}-accepted-notification-log",
                        notification_id=f"{job_id}-accepted-notification",
                        delivery_status="logged",
                        dedupe_key=f"{job_id}:accepted:user_finance_1:desktop:1",
                        delivery_attempt=1,
                        delivered_at=created_at,
                        created_at=created_at,
                    )
                )
    finally:
        engine.dispose()


def _load_job(database_url: str, job_id: str) -> dict[str, object]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
            return dict(row)
    finally:
        engine.dispose()


def _load_current_item(database_url: str, job_id: str) -> dict[str, object]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            row = (
                connection.execute(select(job_items).where(job_items.c.job_id == job_id))
                .mappings()
                .one()
            )
            return dict(row)
    finally:
        engine.dispose()


def _load_item(database_url: str, item_id: str) -> dict[str, object]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            row = (
                connection.execute(select(job_items).where(job_items.c.id == item_id))
                .mappings()
                .one()
            )
            return dict(row)
    finally:
        engine.dispose()


def _load_work_item(database_url: str, job_id: str) -> dict[str, object]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            row = (
                connection.execute(select(work_items).where(work_items.c.job_id == job_id))
                .mappings()
                .one()
            )
            return dict(row)
    finally:
        engine.dispose()


def _load_notifications(database_url: str, job_id: str) -> list[dict[str, object]]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            rows = (
                connection.execute(
                    select(notifications)
                    .where(notifications.c.job_id == job_id)
                    .order_by(notifications.c.message_version, notifications.c.event_type)
                )
                .mappings()
                .all()
            )
            return [dict(row) for row in rows]
    finally:
        engine.dispose()


def _load_audit_reasons(database_url: str, job_id: str, action: str) -> list[dict[str, object]]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            rows = (
                connection.execute(
                    select(audit_logs.c.reason)
                    .where(audit_logs.c.job_id == job_id, audit_logs.c.action == action)
                    .order_by(audit_logs.c.created_at)
                )
                .scalars()
                .all()
            )
            return [json.loads(str(row)) for row in rows]
    finally:
        engine.dispose()


def _count_rows(database_url: str, table_name: str) -> int:
    table = {
        "audit_logs": audit_logs,
        "job_items": job_items,
        "notifications": notifications,
        "notification_logs": notification_logs,
    }[table_name]
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            return int(connection.execute(select(func.count()).select_from(table)).scalar_one())
    finally:
        engine.dispose()


@pytest.fixture()
def task_deadline_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    database_url = _bootstrap_task_deadline_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    yield database_url
    reset_engine_cache()


def test_scan_expires_requires_user_action_deadline_jobs_without_new_job_items(
    task_deadline_db: str,
) -> None:
    task_state = "requires_user_action"
    _seed_deadline_job(
        task_deadline_db,
        job_id=f"job_{task_state}_overdue",
        task_state=task_state,
        deadline_at=NOW - timedelta(seconds=1),
    )
    job_item_count_before = _count_rows(task_deadline_db, "job_items")

    from keeya_api.application.task_deadline import (
        EXPIRED_AUDIT_ACTION,
        process_task_deadline_scan,
    )

    result = process_task_deadline_scan(now=NOW)

    job_id = f"job_{task_state}_overdue"
    job_row = _load_job(task_deadline_db, job_id)
    item_row = _load_current_item(task_deadline_db, job_id)
    work_item_row = _load_work_item(task_deadline_db, job_id)
    notifications_for_job = _load_notifications(task_deadline_db, job_id)
    expired_notification = [
        row for row in notifications_for_job if row["event_type"] == "expired"
    ][0]
    audit_reason = _load_audit_reasons(task_deadline_db, job_id, EXPIRED_AUDIT_ACTION)[0]

    assert result.expired_count == 1
    assert result.reminders_sent == 0
    assert job_row["task_state"] == "expired"
    # 中文说明：
    # deadline 过期 reason 是下游审计、Inbox 和 action-token stale 判断共享的
    # 稳定业务码。本断言刻意使用字面量而不是常量，确保旧
    # `task_deadline_exceeded` 不会通过同步改常量的方式悄悄回流。
    assert job_row["expired_reason"] == "user_action_deadline_exceeded"
    assert job_row["deadline_at"] is None
    assert job_row["required_actor_role"] is None
    assert job_row["required_actor_ref"] is None
    assert item_row["task_state"] == "expired"
    assert item_row["action_token"] is None
    assert item_row["action_expires_at"] is None
    assert item_row["blocked_action_type"] is None
    assert item_row["resume_target"] is None
    assert item_row["lease_owner"] is None
    assert item_row["lease_expires_at"] is None
    assert item_row["heartbeat_at"] is None
    assert work_item_row["closed_at"] is not None
    assert [row["event_type"] for row in notifications_for_job] == ["accepted", "expired"]
    assert expired_notification["summary"] == "job latest message summary"
    assert expired_notification["required_actor_role"] is None
    assert expired_notification["next_action"] is None
    assert expired_notification["deadline_at"] is None
    assert expired_notification["message_version"] == 2
    assert "prompt_manifest:" not in expired_notification["summary"]
    assert audit_reason["event_type"] == "expired"
    assert audit_reason["deadline_field"] == "deadline_at"
    assert audit_reason["reason_code"] == "user_action_deadline_exceeded"
    assert audit_reason["prompt_ref"] == "prompt_manifest:task.deadline.expired"
    assert audit_reason["deadline_at"] == "2026-04-18T11:59:59Z"
    assert _count_rows(task_deadline_db, "job_items") == job_item_count_before


def test_expiration_cas_misses_when_current_item_changes_after_scan(
    task_deadline_db: str,
) -> None:
    job_id = "job_required_action_current_item_changed"
    deadline_at = NOW - timedelta(seconds=1)
    _seed_deadline_job(
        task_deadline_db,
        job_id=job_id,
        task_state="requires_user_action",
        deadline_at=deadline_at,
    )

    from keeya_api.infra.task_deadline_store import SqlTaskDeadlineStore

    store = SqlTaskDeadlineStore()
    candidate = store.scan_deadline_candidates(now=NOW, batch_size=10)[0]
    replacement_item_id = f"{job_id}-replacement-item"
    engine = create_engine(task_deadline_db)
    try:
        with engine.begin() as connection:
            connection.execute(
                job_items.insert().values(
                    id=replacement_item_id,
                    job_id=job_id,
                    item_key="persist_result",
                    seq_no=2,
                    task_state="requires_user_action",
                    job_version=1,
                    blocked_action_type="confirm_fields",
                    action_token="replacement-action-token",
                    action_expires_at=deadline_at,
                    resume_target="persist_result",
                    lease_owner="worker-2",
                    lease_expires_at=deadline_at,
                    heartbeat_at=NOW,
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
            connection.execute(
                jobs.update()
                .where(jobs.c.id == job_id)
                .values(current_job_item_id=replacement_item_id, updated_at=NOW)
            )
    finally:
        engine.dispose()

    expired = store.expire_deadline_job(candidate=candidate, now=NOW)

    job_row = _load_job(task_deadline_db, job_id)
    assert expired is False
    assert job_row["task_state"] == "requires_user_action"
    assert job_row["current_job_item_id"] == replacement_item_id


def test_reminder_send_revalidates_job_state_after_scan(task_deadline_db: str) -> None:
    job_id = "job_reminder_terminal_after_scan"
    deadline_at = NOW + timedelta(hours=23)
    _seed_deadline_job(
        task_deadline_db,
        job_id=job_id,
        task_state="requires_user_action",
        deadline_at=deadline_at,
    )

    from keeya_api.application.notification_deadline_reminder import (
        build_deadline_reminder_dedupe_key,
    )
    from keeya_api.application.task_deadline import REMINDER_AUDIT_ACTION
    from keeya_api.infra.task_deadline_store import SqlTaskDeadlineStore

    store = SqlTaskDeadlineStore()
    candidate = store.scan_deadline_candidates(now=NOW, batch_size=10)[0]
    engine = create_engine(task_deadline_db)
    try:
        with engine.begin() as connection:
            connection.execute(
                jobs.update()
                .where(jobs.c.id == job_id)
                .values(task_state="succeeded", updated_at=NOW)
            )
    finally:
        engine.dispose()

    write_result = store.send_deadline_reminder(
        candidate=candidate,
        reminder_kind="24h",
        dedupe_key=build_deadline_reminder_dedupe_key(
            job_id=candidate.job_id,
            recipient_id=candidate.route.recipient_id,
            channel=candidate.route.channel,
            message_version=candidate.route.message_version,
            reminder_point="24h",
        ),
        now=NOW,
    )

    reminders = [
        row
        for row in _load_notifications(task_deadline_db, job_id)
        if row["event_type"] == "deadline_reminder"
    ]
    assert write_result.notification_sent is False
    assert write_result.audit_backfilled is False
    assert reminders == []
    assert _load_audit_reasons(task_deadline_db, job_id, REMINDER_AUDIT_ACTION) == []


def test_scan_sends_24h_and_2h_reminders_once_using_audit(
    task_deadline_db: str,
) -> None:
    job_id = "job_required_action_due_reminders"
    deadline_at = NOW + timedelta(hours=23)
    _seed_deadline_job(
        task_deadline_db,
        job_id=job_id,
        task_state="requires_user_action",
        deadline_at=deadline_at,
        notification_summary="reusable deadline summary",
        latest_message="reusable deadline summary from latest message",
    )

    from keeya_api.application.task_deadline import (
        REMINDER_AUDIT_ACTION,
        process_task_deadline_scan,
    )

    first = process_task_deadline_scan(now=NOW)
    duplicate_24h = process_task_deadline_scan(now=NOW)
    two_hour_now = deadline_at - timedelta(minutes=90)
    second = process_task_deadline_scan(now=two_hour_now)
    duplicate_2h = process_task_deadline_scan(now=two_hour_now)

    reminders = [
        row
        for row in _load_notifications(task_deadline_db, job_id)
        if row["event_type"] == "deadline_reminder"
    ]
    audit_reasons = _load_audit_reasons(task_deadline_db, job_id, REMINDER_AUDIT_ACTION)

    assert first.reminders_sent == 1
    assert duplicate_24h.reminders_sent == 0
    assert second.reminders_sent == 1
    assert duplicate_2h.reminders_sent == 0
    assert [row["dedupe_key"].rsplit(":", maxsplit=1)[-1] for row in reminders] == [
        "24h",
        "2h",
    ]
    assert [row["summary"] for row in reminders] == [
        "reusable deadline summary from latest message",
        "reusable deadline summary from latest message",
    ]
    assert [reason["reminder_kind"] for reason in audit_reasons] == ["24h", "2h"]
    assert [reason["deadline_field"] for reason in audit_reasons] == [
        "deadline_at",
        "deadline_at",
    ]
    assert [reason["prompt_ref"] for reason in audit_reasons] == [
        "prompt_manifest:task.deadline.reminder.24h",
        "prompt_manifest:task.deadline.reminder.2h",
    ]
    assert all("prompt_manifest:" not in row["summary"] for row in reminders)

    expired = process_task_deadline_scan(now=deadline_at + timedelta(seconds=1))

    assert expired.expired_count == 1
    assert _load_job(task_deadline_db, job_id)["task_state"] == "expired"


def test_scan_uses_job_type_fallback_when_summary_is_prompt_manifest_ref(
    task_deadline_db: str,
) -> None:
    job_id = "job_prompt_manifest_summary"
    _seed_deadline_job(
        task_deadline_db,
        job_id=job_id,
        task_state="requires_user_action",
        deadline_at=NOW + timedelta(hours=23),
        notification_summary="prompt_manifest:backend/prompts/tasks/ingestion/manifest.json",
        latest_message="prompt_manifest:backend/prompts/tasks/ingestion/manifest.json",
    )

    from keeya_api.application.task_deadline import (
        REMINDER_AUDIT_ACTION,
        process_task_deadline_scan,
    )

    result = process_task_deadline_scan(now=NOW)
    reminders = [
        row
        for row in _load_notifications(task_deadline_db, job_id)
        if row["event_type"] == "deadline_reminder"
    ]
    audit_reason = _load_audit_reasons(task_deadline_db, job_id, REMINDER_AUDIT_ACTION)[0]

    assert result.reminders_sent == 1
    assert result.skipped_count == 0
    assert reminders[0]["summary"] == "invoice_ocr"
    assert audit_reason["event_type"] == "deadline_reminder"
    assert audit_reason["reminder_kind"] == "24h"
    assert audit_reason["source_summary_ref"] == "jobs.job_type"
    assert "prompt_manifest:" not in reminders[0]["summary"]


def test_scan_uses_audit_to_skip_reminder_after_scheduler_restart(
    task_deadline_db: str,
) -> None:
    job_id = "job_reminder_audit_already_written"
    deadline_at = NOW + timedelta(hours=23)
    _seed_deadline_job(
        task_deadline_db,
        job_id=job_id,
        task_state="requires_user_action",
        deadline_at=deadline_at,
    )
    engine = create_engine(task_deadline_db)
    try:
        with engine.begin() as connection:
            connection.execute(
                audit_logs.insert().values(
                    id="audit-existing-24h",
                    company_id="company_demo",
                    actor_id="system:task_deadline_scheduler",
                    actor_role="system",
                    action="task.deadline.reminder",
                    object_type="job",
                    object_id=job_id,
                    request_source="scheduler",
                    job_id=job_id,
                    reason=json.dumps(
                        {
                            "event_type": "deadline_reminder",
                            "reminder_kind": "24h",
                            "deadline_at": "2026-04-19T11:00:00Z",
                        },
                        sort_keys=True,
                    ),
                    created_at=NOW,
                )
            )
    finally:
        engine.dispose()

    from keeya_api.application.task_deadline import process_task_deadline_scan

    result = process_task_deadline_scan(now=NOW)

    reminders = [
        row
        for row in _load_notifications(task_deadline_db, job_id)
        if row["event_type"] == "deadline_reminder"
    ]
    assert result.reminders_sent == 0
    assert reminders == []


def test_scan_ignores_expire_at_pending_running_queued_and_terminal_jobs(
    task_deadline_db: str,
) -> None:
    _seed_deadline_job(
        task_deadline_db,
        job_id="job_running_only_expire_at",
        task_state="running",
        deadline_at=None,
        expire_at=NOW - timedelta(minutes=1),
    )
    for state in ["pending", "running", "queued", "succeeded"]:
        _seed_deadline_job(
            task_deadline_db,
            job_id=f"job_{state}",
            task_state=state,
            deadline_at=NOW - timedelta(minutes=1),
        )

    from keeya_api.application.task_deadline import process_task_deadline_scan

    result = process_task_deadline_scan(now=NOW)

    assert result.scanned_count == 0
    assert result.expired_count == 0
    assert _load_job(task_deadline_db, "job_running_only_expire_at")["task_state"] == "running"
    assert _load_job(task_deadline_db, "job_pending")["task_state"] == "pending"
    assert _load_job(task_deadline_db, "job_running")["task_state"] == "running"
    assert _load_job(task_deadline_db, "job_queued")["task_state"] == "queued"
    assert _load_job(task_deadline_db, "job_succeeded")["task_state"] == "succeeded"


def test_summary_source_order_filters_prompt_refs_before_notification_write(
    task_deadline_db: str,
) -> None:
    job_id = "job_prompt_summary_filtered"
    _seed_deadline_job(
        task_deadline_db,
        job_id=job_id,
        task_state="requires_user_action",
        deadline_at=NOW + timedelta(hours=23),
        notification_summary="prior notification summary",
        latest_message="prompt_manifest:task.deadline.reminder.24h",
    )

    from keeya_api.application.task_deadline import (
        REMINDER_AUDIT_ACTION,
        process_task_deadline_scan,
    )

    result = process_task_deadline_scan(now=NOW)

    reminders = [
        row
        for row in _load_notifications(task_deadline_db, job_id)
        if row["event_type"] == "deadline_reminder"
    ]
    audit_reason = _load_audit_reasons(task_deadline_db, job_id, REMINDER_AUDIT_ACTION)[0]
    assert result.reminders_sent == 1
    assert reminders[0]["summary"] == "prior notification summary"
    assert audit_reason["source_summary_ref"] == f"notification:{job_id}-accepted-notification"
    assert "prompt_manifest:" not in reminders[0]["summary"]


def test_prompt_ref_summary_falls_back_to_job_type_for_expired_notification(
    task_deadline_db: str,
) -> None:
    job_id = "job_prompt_fallback_expired"
    _seed_deadline_job(
        task_deadline_db,
        job_id=job_id,
        task_state="requires_user_action",
        deadline_at=NOW - timedelta(seconds=1),
        notification_summary="prompt_manifest:task.deadline.reminder.2h",
        latest_message="prompt_manifest:task.deadline.expired",
    )

    from keeya_api.application.task_deadline import EXPIRED_AUDIT_ACTION, process_task_deadline_scan

    result = process_task_deadline_scan(now=NOW)

    expired_notification = [
        row
        for row in _load_notifications(task_deadline_db, job_id)
        if row["event_type"] == "expired"
    ][0]
    audit_reason = _load_audit_reasons(task_deadline_db, job_id, EXPIRED_AUDIT_ACTION)[0]
    assert result.expired_count == 1
    assert expired_notification["summary"] == "invoice_ocr"
    assert audit_reason["source_summary_ref"] == "jobs.job_type"
    assert "prompt_manifest:" not in expired_notification["summary"]


def test_expiry_cas_requires_current_job_item_match(task_deadline_db: str) -> None:
    job_id = "job_current_item_changed"
    _seed_deadline_job(
        task_deadline_db,
        job_id=job_id,
        task_state="requires_user_action",
        deadline_at=NOW - timedelta(seconds=1),
    )

    from keeya_api.infra.task_deadline_store import SqlTaskDeadlineStore

    store = SqlTaskDeadlineStore()
    candidate = store.scan_deadline_candidates(now=NOW, batch_size=10)[0]
    replacement_item_id = f"{job_id}-replacement-item"
    engine = create_engine(task_deadline_db)
    try:
        with engine.begin() as connection:
            connection.execute(
                job_items.insert().values(
                    id=replacement_item_id,
                    job_id=job_id,
                    item_key="replacement",
                    seq_no=2,
                    task_state="requires_user_action",
                    job_version=1,
                    blocked_action_type="confirm_fields",
                    action_token="replacement-token",
                    action_expires_at=NOW + timedelta(hours=1),
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
            connection.execute(
                jobs.update()
                .where(jobs.c.id == job_id)
                .values(current_job_item_id=replacement_item_id)
            )
    finally:
        engine.dispose()

    expired = store.expire_deadline_job(candidate=candidate, now=NOW)

    job_row = _load_job(task_deadline_db, job_id)
    stale_item = _load_item(task_deadline_db, f"{job_id}-current-item")
    replacement_item = _load_item(task_deadline_db, replacement_item_id)
    assert expired is False
    assert job_row["task_state"] == "requires_user_action"
    assert job_row["current_job_item_id"] == replacement_item_id
    assert stale_item["action_token"] == "action-token"
    assert replacement_item["action_token"] == "replacement-token"
    assert [row["event_type"] for row in _load_notifications(task_deadline_db, job_id)] == [
        "accepted"
    ]


def test_parallel_scheduler_ticks_keep_single_reminder_and_audit(
    task_deadline_db: str,
) -> None:
    job_id = "job_parallel_reminder"
    _seed_deadline_job(
        task_deadline_db,
        job_id=job_id,
        task_state="requires_user_action",
        deadline_at=NOW + timedelta(hours=23),
    )

    from keeya_api.application.task_deadline import process_task_deadline_scan

    barrier = Barrier(2)
    results: list[object] = []

    def _tick() -> None:
        barrier.wait()
        results.append(process_task_deadline_scan(now=NOW))

    threads = [Thread(target=_tick) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    reminders = [
        row
        for row in _load_notifications(task_deadline_db, job_id)
        if row["event_type"] == "deadline_reminder"
    ]
    audits = _load_audit_reasons(task_deadline_db, job_id, "task.deadline.reminder")

    assert len(results) == 2
    assert len(reminders) == 1
    assert len(audits) == 1
