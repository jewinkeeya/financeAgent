from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, update

from keeya_api.infra.database import reset_engine_cache
from keeya_api.infra.ocr_task_store import (
    OcrProcessingDecision,
    apply_processing_decision,
    create_ocr_submission,
    get_next_queued_job,
    get_ocr_task_summary,
    mark_job_running,
)
from keeya_domain import RequiredActionType, SourceChannel, VerificationStatus
from migrations.schema import (
    audit_logs,
    companies,
    invoices,
    job_items,
    jobs,
    metadata,
    notification_logs,
    notifications,
    source_files,
    users,
    work_items,
)


def _bootstrap_runtime_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'ocr_job_restart_recovery.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [{"id": "user_finance_1", "email": "finance@example.com"}],
        )
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": "file_restart_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_restart_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-restart-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                }
            ],
        )
    engine.dispose()
    return database_url


def _pass_decision() -> OcrProcessingDecision:
    return OcrProcessingDecision(
        verification_status=VerificationStatus.PASS,
        required_action_type=None,
        checker_message="OCR completed",
        reason_codes=(),
    )


def _warn_decision() -> OcrProcessingDecision:
    return OcrProcessingDecision(
        verification_status=VerificationStatus.WARN,
        required_action_type=None,
        checker_message="OCR completed with warning",
        reason_codes=("invoice_total_mismatch",),
    )


def _upload_missing_file_decision() -> OcrProcessingDecision:
    return OcrProcessingDecision(
        verification_status=VerificationStatus.FAIL,
        required_action_type=RequiredActionType.UPLOAD_MISSING_FILE,
        checker_message="Upload a clearer invoice file",
        reason_codes=("missing_core_fields:supplier_name",),
    )


def _load_job_identity(database_url: str, job_id: str) -> dict[str, object]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            job_row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
            return {
                "job_id": str(job_row["id"]),
                "job_version": int(job_row["job_version"]),
                "dedupe_key": str(job_row["dedupe_key"]),
            }
    finally:
        engine.dispose()


def _load_job_row(database_url: str, job_id: str) -> dict[str, object]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            return dict(
                connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
            )
    finally:
        engine.dispose()


def _load_parse_item(database_url: str, job_id: str) -> dict[str, object]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            return dict(
                connection.execute(
                    select(job_items).where(
                        job_items.c.job_id == job_id,
                        job_items.c.item_key == "parse_document",
                    )
                ).mappings().one()
            )
    finally:
        engine.dispose()


def _load_job_item(database_url: str, job_id: str, item_key: str) -> dict[str, object]:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            return dict(
                connection.execute(
                    select(job_items).where(
                        job_items.c.job_id == job_id,
                        job_items.c.item_key == item_key,
                    )
                ).mappings().one()
            )
    finally:
        engine.dispose()


def _assert_single_result_and_notifications(database_url: str, job_id: str) -> None:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            invoice_rows = connection.execute(select(invoices)).mappings().all()
            assert len(invoice_rows) == 1
            assert invoice_rows[0]["source_file_id"] == "file_restart_1"
            assert invoice_rows[0]["verification_status"] == "PASS"

            notification_rows = connection.execute(
                select(notifications)
                .where(notifications.c.job_id == job_id)
                .order_by(notifications.c.created_at)
            ).mappings().all()
            assert [row["event_type"] for row in notification_rows] == ["accepted", "completed"]
            assert sum(1 for row in notification_rows if row["event_type"] == "completed") == 1

            notification_log_rows = connection.execute(
                select(notification_logs).order_by(notification_logs.c.created_at)
            ).mappings().all()
            assert len(notification_log_rows) == 2

            audit_rows = connection.execute(
                select(audit_logs)
                .where(audit_logs.c.job_id == job_id)
                .order_by(audit_logs.c.created_at)
            ).mappings().all()
            assert [row["action"] for row in audit_rows] == ["job.created", "job.completed"]
    finally:
        engine.dispose()


def test_restart_recovery_keeps_active_running_job_identity_and_completion_idempotent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_restart_recovery_keeps_active_running_job_identity_and_completion_idempotent
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_restart_1",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    running_job = mark_job_running(submission.job_id)
    identity_before_restart = _load_job_identity(database_url, running_job.job_id)
    active_until = datetime.now(UTC) + timedelta(minutes=5)
    latest_heartbeat = datetime.now(UTC) - timedelta(seconds=5)

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(job_items)
            .where(
                job_items.c.job_id == running_job.job_id,
                job_items.c.item_key == "parse_document",
            )
            .values(
                lease_expires_at=active_until,
                heartbeat_at=latest_heartbeat,
                updated_at=latest_heartbeat,
            )
        )
    engine.dispose()

    reset_engine_cache()
    assert get_next_queued_job(running_job.job_id) is None

    summary = get_ocr_task_summary(company_id="company_demo", job_id=running_job.job_id)
    assert summary.task_state.value == "running"
    assert summary.job_id == identity_before_restart["job_id"]
    assert summary.job_version == identity_before_restart["job_version"]
    assert summary.message_version == 1

    resumed_job = mark_job_running(running_job.job_id)
    assert resumed_job.job_id == running_job.job_id
    assert resumed_job.task_state.value == "running"

    parse_item = _load_parse_item(database_url, running_job.job_id)
    assert parse_item["attempt_count"] == 1
    assert parse_item["lease_owner"] == running_job.job_id
    assert parse_item["lease_expires_at"] is not None
    assert parse_item["heartbeat_at"] is not None

    apply_processing_decision(
        resumed_job,
        _pass_decision(),
        raw_values={"supplier_name": "ACME"},
        normalized_values={"supplier_name": "ACME", "amount_ttc": 120.5},
    )
    apply_processing_decision(
        resumed_job,
        _pass_decision(),
        raw_values={"supplier_name": "ACME"},
        normalized_values={"supplier_name": "ACME", "amount_ttc": 120.5},
    )

    summary = get_ocr_task_summary(company_id="company_demo", job_id=running_job.job_id)
    assert summary.task_state.value == "succeeded"
    assert summary.job_id == identity_before_restart["job_id"]
    assert summary.job_version == identity_before_restart["job_version"]
    assert summary.message_version == 2

    identity_after_completion = _load_job_identity(database_url, running_job.job_id)
    assert identity_after_completion == identity_before_restart
    _assert_single_result_and_notifications(database_url, running_job.job_id)


def test_restart_recovery_reclaims_expired_running_job_without_duplicate_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_restart_recovery_reclaims_expired_running_job_without_duplicate_outputs
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_restart_1",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    running_job = mark_job_running(submission.job_id)
    identity_before_restart = _load_job_identity(database_url, running_job.job_id)
    expired_at = datetime.now(UTC) - timedelta(minutes=2)

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(job_items)
            .where(
                job_items.c.job_id == running_job.job_id,
                job_items.c.item_key == "parse_document",
            )
            .values(
                lease_expires_at=expired_at,
                heartbeat_at=expired_at,
                updated_at=expired_at,
            )
        )
    engine.dispose()

    reset_engine_cache()
    recovered_queued_job = get_next_queued_job(running_job.job_id)
    assert recovered_queued_job is not None
    assert recovered_queued_job.job_id == running_job.job_id
    assert recovered_queued_job.task_state.value == "queued"

    summary = get_ocr_task_summary(company_id="company_demo", job_id=running_job.job_id)
    assert summary.task_state.value == "queued"
    assert summary.job_id == identity_before_restart["job_id"]
    assert summary.job_version == identity_before_restart["job_version"]
    assert summary.message_version == 1

    parse_item = _load_parse_item(database_url, running_job.job_id)
    assert parse_item["task_state"] == "queued"
    assert parse_item["last_error"] == "lease_expired"
    assert parse_item["lease_owner"] is None
    assert parse_item["lease_expires_at"] is None
    assert parse_item["heartbeat_at"] is None
    assert parse_item["attempt_count"] == 1

    reclaimed_job = mark_job_running(running_job.job_id)
    assert reclaimed_job.job_id == running_job.job_id
    assert reclaimed_job.task_state.value == "running"

    parse_item = _load_parse_item(database_url, running_job.job_id)
    assert parse_item["task_state"] == "running"
    assert parse_item["attempt_count"] == 2
    assert parse_item["last_error"] is None
    assert parse_item["lease_owner"] == running_job.job_id
    assert parse_item["lease_expires_at"] is not None
    assert parse_item["heartbeat_at"] is not None

    apply_processing_decision(
        reclaimed_job,
        _pass_decision(),
        raw_values={"supplier_name": "ACME"},
        normalized_values={"supplier_name": "ACME", "amount_ttc": 120.5},
    )
    apply_processing_decision(
        reclaimed_job,
        _pass_decision(),
        raw_values={"supplier_name": "ACME"},
        normalized_values={"supplier_name": "ACME", "amount_ttc": 120.5},
    )

    summary = get_ocr_task_summary(company_id="company_demo", job_id=running_job.job_id)
    assert summary.task_state.value == "succeeded"
    assert summary.job_id == identity_before_restart["job_id"]
    assert summary.job_version == identity_before_restart["job_version"]
    assert summary.message_version == 2

    identity_after_completion = _load_job_identity(database_url, running_job.job_id)
    assert identity_after_completion == identity_before_restart
    _assert_single_result_and_notifications(database_url, running_job.job_id)


@pytest.mark.parametrize("stale_state", ["running", "queued"])
@pytest.mark.parametrize("stale_verification_status", ["pending", "FAIL"])
def test_restart_recovery_backfills_verification_status_without_duplicate_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stale_state: str,
    stale_verification_status: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_restart_recovery_backfills_verification_status_without_duplicate_outputs
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_restart_1",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    running_job = mark_job_running(submission.job_id)
    identity_before_restart = _load_job_identity(database_url, running_job.job_id)
    apply_processing_decision(
        running_job,
        _pass_decision(),
        raw_values={"supplier_name": "ACME"},
        normalized_values={"supplier_name": "ACME", "amount_ttc": 120.5},
    )

    stale_at = datetime.now(UTC) - timedelta(minutes=2)
    parse_item = _load_parse_item(database_url, running_job.job_id)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        parse_values: dict[str, object] = {
            "task_state": stale_state,
            "updated_at": stale_at,
        }
        if stale_state == "running":
            parse_values.update(
                {
                    "lease_owner": running_job.job_id,
                    "lease_expires_at": stale_at,
                    "heartbeat_at": stale_at,
                    "finished_at": None,
                }
            )
        else:
            parse_values.update(
                {
                    "lease_owner": None,
                    "lease_expires_at": None,
                    "heartbeat_at": None,
                }
            )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == parse_item["id"])
            .values(**parse_values)
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == running_job.job_id)
            .values(
                task_state=stale_state,
                verification_status=stale_verification_status,
                current_job_item_id=parse_item["id"],
                latest_message="invoice OCR processing",
                finished_at=None,
                updated_at=stale_at,
            )
        )
    engine.dispose()

    reset_engine_cache()
    assert get_next_queued_job(running_job.job_id) is None

    summary = get_ocr_task_summary(company_id="company_demo", job_id=running_job.job_id)
    assert summary.task_state.value == "succeeded"
    assert summary.verification_status.value == "PASS"
    assert summary.job_id == identity_before_restart["job_id"]
    assert summary.job_version == identity_before_restart["job_version"]
    assert summary.message_version == 2

    recovered_job_row = _load_job_row(database_url, running_job.job_id)
    assert recovered_job_row["verification_status"] == "PASS"
    assert recovered_job_row["latest_message"] == "OCR completed"
    assert recovered_job_row["finished_at"] is not None
    publish_item = _load_job_item(database_url, running_job.job_id, "publish_notification")
    assert recovered_job_row["current_job_item_id"] == publish_item["id"]
    identity_after_recovery = _load_job_identity(database_url, running_job.job_id)
    assert identity_after_recovery == identity_before_restart
    _assert_single_result_and_notifications(database_url, running_job.job_id)


def test_restart_recovery_recreates_missing_completed_notification_once_without_new_result_or_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_restart_recovery_recreates_missing_completed_notification_once_without_new_result_or_audit
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_restart_1",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    running_job = mark_job_running(submission.job_id)
    identity_before_restart = _load_job_identity(database_url, running_job.job_id)
    apply_processing_decision(
        running_job,
        _pass_decision(),
        raw_values={"supplier_name": "ACME"},
        normalized_values={"supplier_name": "ACME", "amount_ttc": 120.5},
    )

    stale_at = datetime.now(UTC) - timedelta(minutes=2)
    parse_item = _load_parse_item(database_url, running_job.job_id)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        completed_notification_ids = connection.execute(
            select(notifications.c.id).where(
                notifications.c.job_id == running_job.job_id,
                notifications.c.event_type == "completed",
            )
        ).scalars().all()
        connection.execute(
            update(job_items)
            .where(job_items.c.id == parse_item["id"])
            .values(
                task_state="running",
                lease_owner=running_job.job_id,
                lease_expires_at=stale_at,
                heartbeat_at=stale_at,
                finished_at=None,
                updated_at=stale_at,
            )
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == running_job.job_id)
            .values(
                task_state="running",
                verification_status="pending",
                current_job_item_id=parse_item["id"],
                latest_message="invoice OCR processing",
                finished_at=None,
                updated_at=stale_at,
            )
        )
        if completed_notification_ids:
            connection.execute(
                notification_logs.delete().where(
                    notification_logs.c.notification_id.in_(completed_notification_ids)
                )
            )
            connection.execute(
                notifications.delete().where(notifications.c.id.in_(completed_notification_ids))
            )
    engine.dispose()

    reset_engine_cache()
    assert get_next_queued_job(running_job.job_id) is None

    summary = get_ocr_task_summary(company_id="company_demo", job_id=running_job.job_id)
    assert summary.task_state.value == "succeeded"
    assert summary.verification_status.value == "PASS"
    assert summary.message_version == 2

    recovered_job_row = _load_job_row(database_url, running_job.job_id)
    assert recovered_job_row["verification_status"] == "PASS"
    assert recovered_job_row["latest_message"] == "invoice OCR completed"
    assert recovered_job_row["finished_at"] is not None
    identity_after_recovery = _load_job_identity(database_url, running_job.job_id)
    assert identity_after_recovery == identity_before_restart

    reset_engine_cache()
    assert get_next_queued_job(running_job.job_id) is None

    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            invoice_rows = connection.execute(select(invoices)).mappings().all()
            assert len(invoice_rows) == 1

            notification_rows = connection.execute(
                select(notifications)
                .where(notifications.c.job_id == running_job.job_id)
                .order_by(notifications.c.created_at)
            ).mappings().all()
            assert [row["event_type"] for row in notification_rows] == ["accepted", "completed"]
            assert [row["message_version"] for row in notification_rows] == [1, 2]
            assert sum(1 for row in notification_rows if row["event_type"] == "completed") == 1

            notification_log_rows = connection.execute(
                select(notification_logs).order_by(notification_logs.c.created_at)
            ).mappings().all()
            assert len(notification_log_rows) == 2

            audit_rows = connection.execute(
                select(audit_logs)
                .where(audit_logs.c.job_id == running_job.job_id)
                .order_by(audit_logs.c.created_at)
            ).mappings().all()
            assert [row["action"] for row in audit_rows] == ["job.created", "job.completed"]
    finally:
        engine.dispose()


def test_restart_recovery_does_not_backfill_terminal_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_restart_recovery_does_not_backfill_terminal_job
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_restart_1",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    running_job = mark_job_running(submission.job_id)
    apply_processing_decision(
        running_job,
        _pass_decision(),
        raw_values={"supplier_name": "ACME"},
        normalized_values={"supplier_name": "ACME", "amount_ttc": 120.5},
    )

    stale_at = datetime.now(UTC) - timedelta(minutes=2)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(jobs)
            .where(jobs.c.id == running_job.job_id)
            .values(
                verification_status="pending",
                latest_message="stale terminal message",
                updated_at=stale_at,
            )
        )
    engine.dispose()

    reset_engine_cache()
    assert get_next_queued_job(running_job.job_id) is None

    recovered_job_row = _load_job_row(database_url, running_job.job_id)
    assert recovered_job_row["task_state"] == "succeeded"
    assert recovered_job_row["verification_status"] == "pending"
    assert recovered_job_row["latest_message"] == "stale terminal message"

    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            notification_rows = connection.execute(
                select(notifications)
                .where(notifications.c.job_id == running_job.job_id)
                .order_by(notifications.c.created_at)
            ).mappings().all()
            assert [row["event_type"] for row in notification_rows] == ["accepted", "completed"]
            assert sum(1 for row in notification_rows if row["event_type"] == "completed") == 1
    finally:
        engine.dispose()


def test_restart_recovery_does_not_reemit_completed_with_warning_notification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_restart_recovery_does_not_reemit_completed_with_warning_notification
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_restart_1",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    running_job = mark_job_running(submission.job_id)
    identity_before_restart = _load_job_identity(database_url, running_job.job_id)
    apply_processing_decision(
        running_job,
        _pass_decision(),
        raw_values={"supplier_name": "ACME"},
        normalized_values={
            "supplier_name": "ACME",
            "invoice_date": "2026-03-18",
            "amount_ttc": 120.5,
        },
    )

    stale_at = datetime.now(UTC) - timedelta(minutes=2)
    parse_item = _load_parse_item(database_url, running_job.job_id)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(notifications)
            .where(
                notifications.c.job_id == running_job.job_id,
                notifications.c.event_type == "completed",
            )
            .values(
                event_type="completed_with_warning",
                summary="OCR completed with warning",
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == parse_item["id"])
            .values(
                task_state="queued",
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=None,
                updated_at=stale_at,
            )
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == running_job.job_id)
            .values(
                task_state="queued",
                verification_status="pending",
                current_job_item_id=parse_item["id"],
                latest_message="invoice OCR processing",
                finished_at=None,
                updated_at=stale_at,
            )
        )
    engine.dispose()

    reset_engine_cache()
    assert get_next_queued_job(running_job.job_id) is None

    summary = get_ocr_task_summary(company_id="company_demo", job_id=running_job.job_id)
    assert summary.task_state.value == "succeeded"
    assert summary.verification_status.value == "PASS"
    assert summary.message_version == 2

    recovered_job_row = _load_job_row(database_url, running_job.job_id)
    assert recovered_job_row["verification_status"] == "PASS"
    assert _load_job_identity(database_url, running_job.job_id) == identity_before_restart

    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            notification_rows = connection.execute(
                select(notifications)
                .where(notifications.c.job_id == running_job.job_id)
                .order_by(notifications.c.created_at)
            ).mappings().all()
            assert [row["event_type"] for row in notification_rows] == [
                "accepted",
                "completed_with_warning",
            ]
            assert sum(
                1
                for row in notification_rows
                if row["event_type"] in {"completed", "completed_with_warning"}
            ) == 1

            audit_rows = connection.execute(
                select(audit_logs)
                .where(audit_logs.c.job_id == running_job.job_id)
                .order_by(audit_logs.c.created_at)
            ).mappings().all()
            assert [row["action"] for row in audit_rows] == ["job.created", "job.completed"]
    finally:
        engine.dispose()


def test_restart_recovery_requeues_upload_missing_file_job_after_supplement_lands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_restart_recovery_requeues_upload_missing_file_job_after_supplement_lands
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_restart_1",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    running_job = mark_job_running(submission.job_id)
    action_job = apply_processing_decision(
        running_job,
        _upload_missing_file_decision(),
        raw_values={"supplier_name": None},
        normalized_values={"amount_ttc": None},
    )
    identity_before_restart = _load_job_identity(database_url, action_job.job_id)
    supplement_at = datetime.now(UTC) + timedelta(minutes=1)

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(source_files)
            .where(source_files.c.id == "file_restart_1")
            .values(
                storage_key="uploads/file_restart_1_retry.pdf",
                checksum="checksum-restart-2",
                file_size=2048,
                updated_at=supplement_at,
            )
        )
    engine.dispose()

    reset_engine_cache()
    recovered_job = get_next_queued_job(action_job.job_id)
    assert recovered_job is not None
    assert recovered_job.job_id == action_job.job_id
    assert recovered_job.task_state.value == "queued"

    summary = get_ocr_task_summary(company_id="company_demo", job_id=action_job.job_id)
    assert summary.task_state.value == "queued"
    assert summary.required_action_type is None
    assert summary.job_id == identity_before_restart["job_id"]
    assert summary.job_version == identity_before_restart["job_version"]
    assert summary.message_version == 2

    parse_item = _load_parse_item(database_url, action_job.job_id)
    checker_item = _load_job_item(database_url, action_job.job_id, "run_checker")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        work_item_row = connection.execute(select(work_items)).mappings().one()
        assert work_item_row["closed_at"] is not None

        notification_rows = connection.execute(
            select(notifications).order_by(notifications.c.created_at)
        ).mappings().all()
        assert [row["event_type"] for row in notification_rows] == [
            "accepted",
            "requires_user_action",
        ]
    engine.dispose()

    assert parse_item["task_state"] == "queued"
    assert checker_item["task_state"] == "pending"
    assert checker_item["blocked_action_type"] is None
    assert checker_item["action_token"] is None

    resumed_job = mark_job_running(action_job.job_id)
    assert resumed_job.job_id == action_job.job_id
    assert resumed_job.task_state.value == "running"
    parse_item = _load_parse_item(database_url, action_job.job_id)
    assert parse_item["task_state"] == "running"
    assert parse_item["attempt_count"] == 2
    identity_after_recovery = _load_job_identity(database_url, action_job.job_id)
    assert identity_after_recovery == identity_before_restart


def test_restart_recovery_does_not_restore_superseded_upload_missing_file_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_restart_recovery_does_not_restore_superseded_upload_missing_file_job
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_restart_1",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    running_job = mark_job_running(submission.job_id)
    action_job = apply_processing_decision(
        running_job,
        _upload_missing_file_decision(),
        raw_values={"supplier_name": None},
        normalized_values={"amount_ttc": None},
    )
    supplement_at = datetime.now(UTC) + timedelta(minutes=1)

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(source_files)
            .where(source_files.c.id == "file_restart_1")
            .values(
                storage_key="uploads/file_restart_1_retry_superseded.pdf",
                checksum="checksum-restart-3",
                file_size=3072,
                updated_at=supplement_at,
            )
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == action_job.job_id)
            .values(superseded_by_job_id="job_newer_upload_1")
        )
    engine.dispose()

    reset_engine_cache()
    assert get_next_queued_job(action_job.job_id) is None

    summary = get_ocr_task_summary(company_id="company_demo", job_id=action_job.job_id)
    assert summary.task_state.value == "expired"
    assert summary.is_expired is True
    assert summary.is_superseded is True
    assert summary.stale_reason == "superseded"
    assert summary.superseded_by_job_id == "job_newer_upload_1"

    engine = create_engine(database_url)
    with engine.begin() as connection:
        work_item_row = connection.execute(select(work_items)).mappings().one()
        assert work_item_row["closed_at"] is not None

        notification_rows = connection.execute(
            select(notifications).order_by(notifications.c.created_at)
        ).mappings().all()
        assert [row["event_type"] for row in notification_rows] == [
            "accepted",
            "requires_user_action",
            "expired",
        ]
    engine.dispose()
