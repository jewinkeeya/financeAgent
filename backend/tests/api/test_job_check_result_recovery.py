from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine, func, select

from keeya_api.infra.job_check_result_store import (
    JobCheckResultPayload,
    record_job_check_result,
    recover_job_from_latest_check_result,
)
from migrations.schema import (
    companies,
    job_check_results,
    jobs,
    metadata,
    notification_logs,
    notifications,
)

NOW = datetime(2026, 4, 16, 12, 0, tzinfo=UTC)


def _bootstrap_runtime_db(tmp_path: Path, *, job_version: int = 2) -> str:
    database_url = f"sqlite:///{tmp_path / 'job_check_result_recovery.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            jobs.insert().values(
                id="job_msg_1",
                company_id="company_demo",
                job_type="benchmark_eval",
                source_channel="system",
                initiator_id="system_benchmark_runner",
                business_ref_type="benchmark_suite",
                business_ref_id="ocr_prompt",
                task_state="succeeded",
                verification_status="pending",
                dedupe_key="benchmark_eval:ocr_prompt:active",
                job_version=job_version,
                latest_message="benchmark evaluation running",
            )
        )
    engine.dispose()
    return database_url


def _payload(
    *,
    result_id: str,
    status: str,
    checked_version: int,
    checked_at: datetime = NOW,
    reason_code: str | None = None,
    summary: str | None = None,
) -> JobCheckResultPayload:
    # 测试 payload 统一从这里构造，避免各用例手写字段时漏掉
    # `checked_version/rule_version` 这两个恢复可信度关键字段。
    return JobCheckResultPayload(
        check_result_id=result_id,
        job_id="job_msg_1",
        checker_name="benchmark_eval_checker",
        status=status,
        reason_code=reason_code,
        summary=summary or f"Benchmark checker returned {status}",
        details={"suite": "ocr_prompt", "status": status},
        checked_version=checked_version,
        rule_version="benchmark_rules_v1",
        checked_at=checked_at,
    )


def _insert_notification(
    connection,
    *,
    notification_id: str,
    event_type: str,
    message_version: int,
    summary: str,
    recipient_id: str = "system_benchmark_runner",
    channel: str = "system",
) -> str:
    dedupe_key = f"job_msg_1:{event_type}:{recipient_id}:{channel}:{message_version}"
    connection.execute(
        notifications.insert().values(
            id=notification_id,
            company_id="company_demo",
            job_id="job_msg_1",
            recipient_id=recipient_id,
            channel=channel,
            event_type=event_type,
            job_type="benchmark_eval",
            task_state="succeeded" if event_type != "accepted" else "queued",
            object_type="benchmark_suite",
            object_id="ocr_prompt",
            summary=summary,
            required_actor_role=None,
            next_action=None,
            deeplink_url="/tasks/job_msg_1",
            deadline_at=None,
            message_version=message_version,
            dedupe_key=dedupe_key,
            created_at=NOW,
        )
    )
    connection.execute(
        notification_logs.insert().values(
            id=f"log_{notification_id}",
            notification_id=notification_id,
            delivery_status="logged",
            dedupe_key=dedupe_key,
            delivery_attempt=1,
            delivered_at=NOW,
            created_at=NOW,
        )
    )
    return dedupe_key


def test_recovery_backfills_job_verification_from_latest_current_version_check(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recovery_backfills_job_verification_from_latest_current_version_check
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path, job_version=2)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        record_job_check_result(
            connection,
            _payload(
                result_id="check_old_version",
                status="FAIL",
                checked_version=1,
                checked_at=NOW + timedelta(hours=1),
                reason_code="old_version_failure",
            ),
        )
        record_job_check_result(
            connection,
            _payload(
                result_id="check_current_version",
                status="WARN",
                checked_version=2,
                checked_at=NOW,
                reason_code="regression_detected",
            ),
        )

        outcome = recover_job_from_latest_check_result(
            connection,
            job_id="job_msg_1",
            now=NOW,
        )

        job_row = connection.execute(select(jobs).where(jobs.c.id == "job_msg_1")).mappings().one()
        assert job_row["verification_status"] == "WARN"
        assert job_row["latest_message"] == "Benchmark checker returned WARN"
        assert outcome.check_result_id == "check_current_version"
        assert outcome.verification_backfilled is True
        assert outcome.terminal_message_decision == "backfill_missing"
    engine.dispose()


def test_recovery_backfills_missing_terminal_notification_with_stable_dedupe(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recovery_backfills_missing_terminal_notification_with_stable_dedupe
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path, job_version=2)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        _insert_notification(
            connection,
            notification_id="notification_accepted",
            event_type="accepted",
            message_version=1,
            summary="benchmark evaluation accepted",
        )
        record_job_check_result(
            connection,
            _payload(
                result_id="check_pass",
                status="PASS",
                checked_version=2,
                summary="Benchmark evaluation passed",
            ),
        )

        outcome = recover_job_from_latest_check_result(
            connection,
            job_id="job_msg_1",
            now=NOW,
        )

        rows = connection.execute(
            select(notifications).order_by(notifications.c.message_version)
        ).mappings().all()
        log_rows = connection.execute(
            select(notification_logs).order_by(notification_logs.c.created_at)
        ).mappings().all()

        assert [row["event_type"] for row in rows] == ["accepted", "completed"]
        assert [row["message_version"] for row in rows] == [1, 2]
        assert rows[1]["summary"] == "Benchmark evaluation passed"
        assert rows[1]["dedupe_key"] == (
            "job_msg_1:completed:system_benchmark_runner:system:2"
        )
        assert outcome.terminal_notification_id == rows[1]["id"]
        assert outcome.terminal_dedupe_key == rows[1]["dedupe_key"]
        assert [row["dedupe_key"] for row in log_rows] == [
            "job_msg_1:accepted:system_benchmark_runner:system:1",
            "job_msg_1:completed:system_benchmark_runner:system:2",
        ]
    engine.dispose()


def test_recovery_reuses_existing_terminal_notification_and_is_idempotent(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recovery_reuses_existing_terminal_notification_and_is_idempotent
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path, job_version=2)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        _insert_notification(
            connection,
            notification_id="notification_accepted",
            event_type="accepted",
            message_version=1,
            summary="benchmark evaluation accepted",
        )
        existing_dedupe_key = _insert_notification(
            connection,
            notification_id="notification_completed",
            event_type="completed",
            message_version=2,
            summary="Benchmark evaluation passed",
        )
        record_job_check_result(
            connection,
            _payload(
                result_id="check_pass",
                status="PASS",
                checked_version=2,
                summary="Benchmark evaluation passed",
            ),
        )

        first_outcome = recover_job_from_latest_check_result(
            connection,
            job_id="job_msg_1",
            now=NOW,
        )
        second_outcome = recover_job_from_latest_check_result(
            connection,
            job_id="job_msg_1",
            now=NOW,
        )

        notification_count = connection.execute(
            select(func.count()).select_from(notifications)
        ).scalar_one()
        log_count = connection.execute(
            select(func.count()).select_from(notification_logs)
        ).scalar_one()
        job_row = connection.execute(select(jobs).where(jobs.c.id == "job_msg_1")).mappings().one()

        assert notification_count == 2
        assert log_count == 2
        assert job_row["verification_status"] == "PASS"
        assert first_outcome.verification_backfilled is True
        assert first_outcome.terminal_message_decision == "reuse_existing"
        assert first_outcome.terminal_dedupe_key == existing_dedupe_key
        assert second_outcome.verification_backfilled is False
        assert second_outcome.terminal_message_decision == "reuse_existing"
        assert second_outcome.terminal_dedupe_key == existing_dedupe_key
    engine.dispose()


def test_recovery_backfills_expected_warning_terminal_when_completed_exists(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recovery_backfills_expected_warning_terminal_when_completed_exists
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path, job_version=2)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        _insert_notification(
            connection,
            notification_id="notification_accepted",
            event_type="accepted",
            message_version=1,
            summary="benchmark evaluation accepted",
        )
        _insert_notification(
            connection,
            notification_id="notification_completed",
            event_type="completed",
            message_version=2,
            summary="stale completed notification",
        )
        record_job_check_result(
            connection,
            _payload(
                result_id="check_warn",
                status="WARN",
                checked_version=2,
                reason_code="regression_detected",
                summary="Benchmark completed with warning",
            ),
        )

        outcome = recover_job_from_latest_check_result(
            connection,
            job_id="job_msg_1",
            now=NOW,
        )

        rows = connection.execute(
            select(notifications).order_by(notifications.c.message_version)
        ).mappings().all()
        assert [row["event_type"] for row in rows] == [
            "accepted",
            "completed",
            "completed_with_warning",
        ]
        assert rows[-1]["dedupe_key"].startswith(
            "job_msg_1:completed_with_warning:system_benchmark_runner:system:"
        )
        assert outcome.terminal_message_decision == "backfill_missing"
        assert outcome.terminal_notification_id == rows[-1]["id"]
    engine.dispose()


def test_recovery_backfills_expected_route_when_terminal_exists_for_other_channel(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recovery_backfills_expected_route_when_terminal_exists_for_other_channel
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path, job_version=2)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        _insert_notification(
            connection,
            notification_id="notification_accepted",
            event_type="accepted",
            message_version=1,
            summary="benchmark evaluation accepted",
        )
        _insert_notification(
            connection,
            notification_id="notification_completed_desktop",
            event_type="completed",
            message_version=2,
            summary="completed on another route",
            channel="desktop",
        )
        record_job_check_result(
            connection,
            _payload(
                result_id="check_pass",
                status="PASS",
                checked_version=2,
                summary="Benchmark evaluation passed",
            ),
        )

        outcome = recover_job_from_latest_check_result(
            connection,
            job_id="job_msg_1",
            now=NOW,
        )

        rows = connection.execute(
            select(notifications).order_by(notifications.c.message_version)
        ).mappings().all()
        assert [row["channel"] for row in rows if row["event_type"] == "completed"] == [
            "desktop",
            "system",
        ]
        assert outcome.terminal_message_decision == "backfill_missing"
        assert outcome.terminal_dedupe_key is not None
        assert outcome.terminal_dedupe_key.startswith(
            "job_msg_1:completed:system_benchmark_runner:system:"
        )
    engine.dispose()


def test_recovery_uses_stable_tie_breaker_for_current_version_checker_results(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recovery_uses_stable_tie_breaker_for_current_version_checker_results
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path, job_version=2)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        record_job_check_result(
            connection,
            _payload(
                result_id="check_a",
                status="PASS",
                checked_version=2,
                checked_at=NOW,
                summary="older lexical checker result",
            ),
        )
        record_job_check_result(
            connection,
            _payload(
                result_id="check_z",
                status="WARN",
                checked_version=2,
                checked_at=NOW,
                reason_code="tie_breaker_warning",
                summary="newer lexical checker result",
            ),
        )
        # 强制两个 current-version checker 结果拥有完全相同的时间戳，
        # 这样测试能精确守住 merge-plan 里的 `checked_at, created_at, id` 稳定排序。
        connection.execute(
            job_check_results.update()
            .where(job_check_results.c.id.in_(("check_a", "check_z")))
            .values(created_at=NOW)
        )

        outcome = recover_job_from_latest_check_result(
            connection,
            job_id="job_msg_1",
            now=NOW,
        )

        job_row = connection.execute(select(jobs).where(jobs.c.id == "job_msg_1")).mappings().one()
        assert outcome.check_result_id == "check_z"
        assert job_row["verification_status"] == "WARN"
        assert job_row["latest_message"] == "newer lexical checker result"
    engine.dispose()


def test_recovery_ignores_previous_version_checker_result(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recovery_ignores_previous_version_checker_result
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path, job_version=2)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        record_job_check_result(
            connection,
            _payload(
                result_id="check_old_version",
                status="FAIL",
                checked_version=1,
                checked_at=NOW + timedelta(hours=1),
                reason_code="old_version_failure",
            ),
        )

        outcome = recover_job_from_latest_check_result(
            connection,
            job_id="job_msg_1",
            now=NOW,
        )

        job_row = connection.execute(select(jobs).where(jobs.c.id == "job_msg_1")).mappings().one()
        notification_count = connection.execute(
            select(func.count()).select_from(notifications)
        ).scalar_one()
        assert job_row["verification_status"] == "pending"
        assert notification_count == 0
        assert outcome.check_result_id is None
        assert outcome.verification_backfilled is False
        assert outcome.terminal_message_decision == "skip_no_current_check_result"
    engine.dispose()
