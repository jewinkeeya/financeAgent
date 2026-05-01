from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, update

from keeya_api.infra.database import reset_engine_cache
from migrations.schema import (
    bank_accounts,
    companies,
    job_items,
    jobs,
    user_company_access,
    metadata,
    notification_logs,
    notifications,
    sessions,
    users,
    work_items,
)


def _bootstrap_deadline_reminder_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'task_deadline_reminder_runtime.db'}"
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
        connection.execute(
            user_company_access.insert().values(
                id="access_finance_1",
                company_id="company_demo",
                user_id="user_finance_1",
                role="finance",
            )
        )
        connection.execute(
            sessions.insert().values(
                id="local:desktop:user_finance_1",
                company_id="company_demo",
                actor_id="user_finance_1",
                actor_type="user",
                channel="desktop",
            )
        )
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo_1",
                company_id="company_demo",
                display_name="BNP Main Account",
            )
        )
    engine.dispose()
    return database_url


def _seed_bank_requires_user_action(
    database_url: str,
    *,
    job_id: str = "job_bank_warn_1",
) -> str:
    source_file_id = f"{job_id}_source_file"
    checker_item_id = f"{job_id}-checker"
    work_item_id = f"{job_id}-work-item"
    accepted_notification_id = f"{job_id}-accepted"
    action_notification_id = f"{job_id}-requires-user-action"
    created_at = datetime(2026, 4, 15, 12, 0, tzinfo=UTC)
    deadline_at = created_at + timedelta(days=2)

    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            # 这里不再走 bank statement worker runtime，是因为当前工作区里
            # 该链路存在与本任务无关的未完成改动，会让“统一扫描 reminder”测试被外部
            # NameError 干扰。这个辅助种子只负责把共享表放到一个可信的
            # `requires_user_action` 形态，用来验证本任务关心的扫描/提醒闭环。
            connection.execute(
                jobs.insert().values(
                    id=job_id,
                    company_id="company_demo",
                    job_type="bank_statement_parse",
                    source_channel="desktop",
                    initiator_id="user_finance_1",
                    required_actor_role="finance",
                    required_actor_ref="user_finance_1",
                    business_ref_type="source_file",
                    business_ref_id=source_file_id,
                    task_state="requires_user_action",
                    verification_status="WARN",
                    dedupe_key=f"company_demo:bank_statement_parse:{source_file_id}",
                    job_version=1,
                    latest_message="parsed 2 transaction rows with review warnings",
                    deadline_at=deadline_at,
                    current_job_item_id=checker_item_id,
                    created_at=created_at,
                    updated_at=created_at,
                )
            )
            connection.execute(
                job_items.insert().values(
                    id=checker_item_id,
                    job_id=job_id,
                    item_key="run_checker",
                    seq_no=3,
                    task_state="requires_user_action",
                    job_version=1,
                    blocked_action_type="confirm_fields",
                    action_token=f"{job_id}_action_token",
                    action_expires_at=deadline_at,
                    resume_target="persist_result",
                    created_at=created_at,
                    updated_at=created_at,
                )
            )
            connection.execute(
                work_items.insert().values(
                    id=work_item_id,
                    company_id="company_demo",
                    job_id=job_id,
                    object_type="bank_statement_candidate",
                    object_id=source_file_id,
                    shell_state="inbox",
                    business_state="pending_user_action",
                    required_action_type="confirm_fields",
                    assignee_user_id="user_finance_1",
                    assignee_role="finance",
                    summary="parsed 2 transaction rows with review warnings",
                    deeplink_url=f"keeya://tasks/{job_id}",
                    deadline_at=deadline_at,
                    created_at=created_at,
                    updated_at=created_at,
                )
            )
            connection.execute(
                notifications.insert(),
                [
                    {
                        "id": accepted_notification_id,
                        "company_id": "company_demo",
                        "job_id": job_id,
                        "recipient_id": "user_finance_1",
                        "channel": "desktop",
                        "event_type": "accepted",
                        "job_type": "bank_statement_parse",
                        "task_state": "queued",
                        "object_type": "bank_statement_candidate",
                        "object_id": source_file_id,
                        "summary": "bank statement parse task accepted",
                        "required_actor_role": None,
                        "next_action": None,
                        "deeplink_url": f"keeya://tasks/{job_id}",
                        "deadline_at": None,
                        "message_version": 1,
                        "dedupe_key": f"{job_id}:accepted:user_finance_1:desktop:1",
                        "created_at": created_at,
                    },
                    {
                        "id": action_notification_id,
                        "company_id": "company_demo",
                        "job_id": job_id,
                        "recipient_id": "user_finance_1",
                        "channel": "desktop",
                        "event_type": "requires_user_action",
                        "job_type": "bank_statement_parse",
                        "task_state": "requires_user_action",
                        "object_type": "bank_statement_candidate",
                        "object_id": source_file_id,
                        "summary": "parsed 2 transaction rows with review warnings",
                        "required_actor_role": "finance",
                        "next_action": "confirm_fields",
                        "deeplink_url": f"keeya://tasks/{job_id}",
                        "deadline_at": deadline_at,
                        "message_version": 2,
                        "dedupe_key": (
                            f"{job_id}:requires_user_action:user_finance_1:desktop:2"
                        ),
                        "created_at": created_at + timedelta(minutes=1),
                    },
                ],
            )
            connection.execute(
                notification_logs.insert(),
                [
                    {
                        "id": f"{accepted_notification_id}-log",
                        "notification_id": accepted_notification_id,
                        "delivery_status": "logged",
                        "dedupe_key": f"{job_id}:accepted:user_finance_1:desktop:1",
                        "delivery_attempt": 1,
                        "delivered_at": created_at,
                        "created_at": created_at,
                    },
                    {
                        "id": f"{action_notification_id}-log",
                        "notification_id": action_notification_id,
                        "delivery_status": "logged",
                        "dedupe_key": (
                            f"{job_id}:requires_user_action:user_finance_1:desktop:2"
                        ),
                        "delivery_attempt": 1,
                        "delivered_at": created_at + timedelta(minutes=1),
                        "created_at": created_at + timedelta(minutes=1),
                    },
                ],
            )
    finally:
        engine.dispose()
    return job_id


def _load_requires_user_action_notification(
    *,
    database_url: str,
    job_id: str,
) -> dict[str, object]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            row = connection.execute(
                select(notifications)
                .where(
                    notifications.c.job_id == job_id,
                    notifications.c.event_type == "requires_user_action",
                )
                .order_by(notifications.c.message_version.desc())
            ).mappings().first()
    finally:
        engine.dispose()

    assert row is not None
    return dict(row)


def _set_deadline_for_active_round(
    *,
    database_url: str,
    job_id: str,
    deadline_at: datetime,
) -> None:
    base_notification = _load_requires_user_action_notification(
        database_url=database_url,
        job_id=job_id,
    )
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                update(jobs)
                .where(jobs.c.id == job_id)
                .values(deadline_at=deadline_at)
            )
            connection.execute(
                update(notifications)
                .where(notifications.c.id == str(base_notification["id"]))
                .values(deadline_at=deadline_at)
            )
    finally:
        engine.dispose()


def _insert_new_requires_user_action_round(
    *,
    database_url: str,
    job_id: str,
    deadline_at: datetime,
) -> int:
    base_notification = _load_requires_user_action_notification(
        database_url=database_url,
        job_id=job_id,
    )
    base_message_version = base_notification["message_version"]
    assert isinstance(base_message_version, int)
    new_message_version = base_message_version + 1
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                update(jobs)
                .where(jobs.c.id == job_id)
                .values(deadline_at=deadline_at)
            )
            connection.execute(
                notifications.insert().values(
                    id=f"{job_id}-round-{new_message_version}",
                    company_id=base_notification["company_id"],
                    job_id=job_id,
                    recipient_id=base_notification["recipient_id"],
                    channel=base_notification["channel"],
                    event_type="requires_user_action",
                    job_type=base_notification["job_type"],
                    task_state=base_notification["task_state"],
                    object_type=base_notification["object_type"],
                    object_id=base_notification["object_id"],
                    summary=base_notification["summary"],
                    required_actor_role=base_notification["required_actor_role"],
                    next_action=base_notification["next_action"],
                    deeplink_url=base_notification["deeplink_url"],
                    deadline_at=deadline_at,
                    message_version=new_message_version,
                    dedupe_key=f"{job_id}:requires_user_action:{new_message_version}",
                    created_at=deadline_at - timedelta(days=1),
                )
            )
        return new_message_version
    finally:
        engine.dispose()


def _load_deadline_reminders(
    *,
    database_url: str,
    job_id: str | None = None,
) -> list[dict[str, object]]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            statement = select(notifications).where(
                notifications.c.event_type == "deadline_reminder"
            )
            if job_id is not None:
                statement = statement.where(notifications.c.job_id == job_id)
            rows = connection.execute(
                statement.order_by(notifications.c.created_at, notifications.c.message_version)
            ).mappings().all()
    finally:
        engine.dispose()
    return [dict(row) for row in rows]


def _count_notification_logs(database_url: str) -> int:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            return len(connection.execute(select(notification_logs)).mappings().all())
    finally:
        engine.dispose()


def test_legacy_deadline_reminder_wrapper_delegates_without_opening_db(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    中文说明：
    本测试守住 merge-plan 的 legacy wrapper 边界：`task_reminder.py` 只能委托
    canonical `application.task_deadline.process_task_deadlines`，不能再自己打开 DB、
    扫描候选或写 `deadline_reminder`。返回值保持旧接口语义，只返回提醒发送数，
    不把 expired 计入 reminder count。
    """
    from keeya_api.application.task_deadline import DeadlineProcessResult
    from keeya_worker.runtime import task_reminder

    calls: list[dict[str, object]] = []

    def _canonical_process(*, now: datetime | None = None) -> DeadlineProcessResult:
        calls.append({"now": now})
        return DeadlineProcessResult(
            scanned_jobs=9,
            reminder_notifications_sent=3,
            expired_jobs=2,
        )

    monkeypatch.setattr(task_reminder, "process_task_deadlines", _canonical_process, raising=False)
    monkeypatch.setattr(
        task_reminder,
        "get_engine",
        lambda: pytest.fail("legacy wrapper must not open DB directly"),
        raising=False,
    )

    assert (
        task_reminder.process_task_deadline_reminders(
            now=datetime(2026, 4, 16, 12, 0, tzinfo=UTC)
        )
        == 3
    )
    assert calls == [{"now": datetime(2026, 4, 16, 12, 0, tzinfo=UTC)}]


def test_legacy_deadline_reminder_module_has_no_direct_candidate_or_insert_path() -> None:
    """
    中文说明：
    这是结构性回归测试，用来防止 legacy wrapper 重新引入旧 SQL 扫描和直接
    `insert_task_notification` 写入路径。真正 SQL 边界只能留在
    `infra/task_deadline_store.py`，worker runtime 不应持有 schema 表或通知写入函数。
    """
    import inspect

    from keeya_worker.runtime import task_reminder

    source = inspect.getsource(task_reminder)
    assert "insert_task_notification" not in source
    assert "_load_candidates" not in source
    assert "select(" not in source


def test_canonical_scan_then_legacy_wrapper_does_not_double_send(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    中文说明：
    同一轮 deadline 已由 canonical scheduler 发送 reminder 后，legacy wrapper
    再被旧调用方触发时必须复用同一条 canonical 规则并返回 0，证明不会出现
    scheduler 与 wrapper 两套路径双发 `deadline_reminder`。
    """
    database_url = _bootstrap_deadline_reminder_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    bank_job_id = _seed_bank_requires_user_action(database_url)
    now = datetime(2026, 4, 16, 12, 0, tzinfo=UTC)
    _set_deadline_for_active_round(
        database_url=database_url,
        job_id=bank_job_id,
        deadline_at=now + timedelta(hours=23),
    )

    from keeya_api.application.task_deadline import process_task_deadline_scan
    from keeya_worker.runtime.task_reminder import process_task_deadline_reminders

    canonical_result = process_task_deadline_scan(now=now)
    legacy_count = process_task_deadline_reminders(now=now)

    reminder_rows = _load_deadline_reminders(database_url=database_url, job_id=bank_job_id)
    assert canonical_result.reminders_sent == 1
    assert legacy_count == 0
    assert len(reminder_rows) == 1
    reset_engine_cache()


def test_process_task_deadline_reminders_scans_required_action_jobs_and_logs_consistently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
        test_process_task_deadline_reminders_scans_required_action_jobs_and_logs_consistently
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_deadline_reminder_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    first_job_id = _seed_bank_requires_user_action(
        database_url,
        job_id="job_bank_warn_early_window",
    )
    bank_job_id = _seed_bank_requires_user_action(database_url)
    now = datetime(2026, 4, 16, 12, 0, tzinfo=UTC)

    # 这里故意把两条链路放到不同的 overdue 窗口，
    # 一条只该触发 24h，另一条已经错过 24h 和 2h，必须只补发 2h。
    # 这样一条测试就能同时守住“统一扫描”和“只补发最晚未发送点”两个约束。
    _set_deadline_for_active_round(
        database_url=database_url,
        job_id=first_job_id,
        deadline_at=now + timedelta(hours=23),
    )
    _set_deadline_for_active_round(
        database_url=database_url,
        job_id=bank_job_id,
        deadline_at=now + timedelta(minutes=90),
    )
    log_count_before = _count_notification_logs(database_url)

    from keeya_worker.runtime.task_reminder import process_task_deadline_reminders

    assert process_task_deadline_reminders(now=now) == 2

    first_message_version = _load_requires_user_action_notification(
        database_url=database_url,
        job_id=first_job_id,
    )["message_version"]
    bank_message_version = _load_requires_user_action_notification(
        database_url=database_url,
        job_id=bank_job_id,
    )["message_version"]
    reminder_rows = _load_deadline_reminders(database_url=database_url)
    reminder_summary = sorted(
        [
            (row["job_id"], row["message_version"], row["dedupe_key"])
            for row in reminder_rows
        ]
    )
    assert reminder_summary == sorted([
        (
            first_job_id,
            first_message_version,
            (
                f"{first_job_id}:deadline_reminder:"
                f"{first_message_version}:user_finance_1:desktop:24h"
            ),
        ),
        (
            bank_job_id,
            bank_message_version,
            (
                f"{bank_job_id}:deadline_reminder:"
                f"{bank_message_version}:user_finance_1:desktop:2h"
            ),
        ),
    ])

    # 中文说明：
    # legacy wrapper 不再拥有 telemetry logger；这里改为验证 canonical store 的
    # notification/log 事实，避免测试重新绑定旧 worker 直写实现细节。
    assert _count_notification_logs(database_url) == log_count_before + 2
    reset_engine_cache()


def test_process_task_deadline_reminders_reuses_latest_requires_user_action_round(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_process_task_deadline_reminders_reuses_latest_requires_user_action_round
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_deadline_reminder_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    job_id = _seed_bank_requires_user_action(database_url)
    now = datetime(2026, 4, 16, 12, 0, tzinfo=UTC)
    new_message_version = _insert_new_requires_user_action_round(
        database_url=database_url,
        job_id=job_id,
        deadline_at=now + timedelta(minutes=90),
    )

    from keeya_worker.runtime.task_reminder import process_task_deadline_reminders

    assert process_task_deadline_reminders(now=now) == 1

    reminder_rows = _load_deadline_reminders(database_url=database_url, job_id=job_id)
    assert len(reminder_rows) == 1
    assert reminder_rows[0]["message_version"] == new_message_version
    assert reminder_rows[0]["dedupe_key"] == (
        f"{job_id}:deadline_reminder:{new_message_version}:user_finance_1:desktop:2h"
    )
    reset_engine_cache()


def test_process_task_deadline_reminders_does_not_backfill_older_point_after_2h_sent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_process_task_deadline_reminders_does_not_backfill_older_point_after_2h_sent
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_deadline_reminder_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    job_id = _seed_bank_requires_user_action(database_url)
    first_tick = datetime(2026, 4, 16, 12, 0, tzinfo=UTC)
    second_tick = first_tick + timedelta(minutes=30)
    _set_deadline_for_active_round(
        database_url=database_url,
        job_id=job_id,
        deadline_at=first_tick + timedelta(minutes=90),
    )

    from keeya_worker.runtime.task_reminder import process_task_deadline_reminders

    assert process_task_deadline_reminders(now=first_tick) == 1
    log_count_after_first_tick = _count_notification_logs(database_url)
    assert process_task_deadline_reminders(now=second_tick) == 0

    base_message_version = _load_requires_user_action_notification(
        database_url=database_url,
        job_id=job_id,
    )["message_version"]
    reminder_rows = _load_deadline_reminders(database_url=database_url, job_id=job_id)
    assert len(reminder_rows) == 1
    assert reminder_rows[0]["dedupe_key"] == (
        f"{job_id}:deadline_reminder:{base_message_version}:user_finance_1:desktop:2h"
    )
    assert _count_notification_logs(database_url) == log_count_after_first_tick
    reset_engine_cache()


def test_process_task_deadline_reminders_allows_new_route_after_old_route_sent_same_round(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_process_task_deadline_reminders_allows_new_route_after_old_route_sent_same_round
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_deadline_reminder_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    job_id = _seed_bank_requires_user_action(database_url)
    now = datetime(2026, 4, 16, 12, 0, tzinfo=UTC)
    _set_deadline_for_active_round(
        database_url=database_url,
        job_id=job_id,
        deadline_at=now + timedelta(hours=23),
    )

    base_notification = _load_requires_user_action_notification(
        database_url=database_url,
        job_id=job_id,
    )
    base_message_version = base_notification["message_version"]
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                notifications.insert().values(
                    id=f"{job_id}-old-route-reminder",
                    company_id=base_notification["company_id"],
                    job_id=job_id,
                    recipient_id="user_finance_1",
                    channel="desktop",
                    event_type="deadline_reminder",
                    job_type=base_notification["job_type"],
                    task_state=base_notification["task_state"],
                    object_type=base_notification["object_type"],
                    object_id=base_notification["object_id"],
                    summary=base_notification["summary"],
                    required_actor_role=base_notification["required_actor_role"],
                    next_action=base_notification["next_action"],
                    deeplink_url=base_notification["deeplink_url"],
                    deadline_at=base_notification["deadline_at"],
                    message_version=base_message_version,
                    dedupe_key=(
                        f"{job_id}:deadline_reminder:"
                        f"{base_message_version}:user_finance_1:desktop:24h"
                    ),
                    created_at=base_notification["created_at"] - timedelta(seconds=1),
                )
            )
            connection.execute(
                update(notifications)
                .where(notifications.c.id == str(base_notification["id"]))
                .values(recipient_id="user_employee_1", channel="team_bot")
            )
    finally:
        engine.dispose()

    from keeya_worker.runtime.task_reminder import process_task_deadline_reminders

    assert process_task_deadline_reminders(now=now) == 1

    reminder_rows = _load_deadline_reminders(database_url=database_url, job_id=job_id)
    dedupe_keys = {str(row["dedupe_key"]) for row in reminder_rows}
    assert dedupe_keys == {
        f"{job_id}:deadline_reminder:{base_message_version}:user_finance_1:desktop:24h",
        f"{job_id}:deadline_reminder:{base_message_version}:user_employee_1:team_bot:24h",
    }
    reset_engine_cache()


def test_process_task_deadline_reminders_skips_logs_and_telemetry_when_insert_hits_unique_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_process_task_deadline_reminders_skips_logs_and_telemetry_when_insert_hits_unique_key
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_deadline_reminder_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    job_id = _seed_bank_requires_user_action(database_url)
    now = datetime(2026, 4, 16, 12, 0, tzinfo=UTC)
    _set_deadline_for_active_round(
        database_url=database_url,
        job_id=job_id,
        deadline_at=now + timedelta(hours=23),
    )

    base_notification = _load_requires_user_action_notification(
        database_url=database_url,
        job_id=job_id,
    )
    base_message_version = base_notification["message_version"]
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                notifications.insert().values(
                    id=f"{job_id}-deadline-reminder-existing",
                    company_id=base_notification["company_id"],
                    job_id=job_id,
                    recipient_id=base_notification["recipient_id"],
                    channel=base_notification["channel"],
                    event_type="deadline_reminder",
                    job_type=base_notification["job_type"],
                    task_state=base_notification["task_state"],
                    object_type=base_notification["object_type"],
                    object_id=base_notification["object_id"],
                    summary=base_notification["summary"],
                    required_actor_role=base_notification["required_actor_role"],
                    next_action=base_notification["next_action"],
                    deeplink_url=base_notification["deeplink_url"],
                    deadline_at=base_notification["deadline_at"],
                    message_version=base_message_version,
                    dedupe_key=(
                        f"{job_id}:deadline_reminder:"
                        f"{base_message_version}:user_finance_1:desktop:24h"
                    ),
                    created_at=now,
                )
            )
    finally:
        engine.dispose()

    from keeya_worker.runtime.task_reminder import process_task_deadline_reminders

    log_count_before = _count_notification_logs(database_url)
    # 中文说明：
    # 旧测试曾 patch worker 私有 `_load_sent_reminder_points` 强行走唯一键冲突；
    # wrapper 收敛后私有扫描函数应不存在。这里直接预置 canonical dedupe key，
    # 验证 wrapper 不会补写第二条 notification log。
    assert process_task_deadline_reminders(now=now) == 0

    assert _count_notification_logs(database_url) == log_count_before
    assert len(_load_deadline_reminders(database_url=database_url, job_id=job_id)) == 1
    reset_engine_cache()
