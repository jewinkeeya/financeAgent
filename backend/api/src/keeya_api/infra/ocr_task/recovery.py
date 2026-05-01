from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.job_recovery import JobRecoveryInput, recover_job
from keeya_api.infra.ocr_invoice_record_store import (
    ocr_invoice_records,
)
from keeya_domain import (
    Channel,
    RequiredActionType,
    SourceChannel,
    TaskState,
    VerificationStatus,
)
from migrations.schema import (
    invoices,
    job_items,
    jobs,
    notifications,
    source_files,
    work_items,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    _TERMINAL_TASK_STATES,
    EXPIRED_REASON_SUPERSEDED_BY_NEWER_VERSION,
    EXPIRED_REASON_USER_ACTION_DEADLINE_EXCEEDED,
    OCR_BUSINESS_REF_TYPE,
    OCR_JOB_TYPE,
    TIMEOUT_REASON_LEASE_EXPIRED,
    RequiredActionNotFoundError,
    _RequiredActionErrorSet,
)
from .storage import (
    _insert_audit_log,
    _insert_notification,
    _load_job_item_map,
)
from .value_helpers import (
    _as_utc_datetime,
    _build_deeplink,
    _request_source_for_source_channel,
    _utc_now,
)


def _build_job_recovery_input(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    current_item: RowMapping | dict[str, Any] | None,
) -> JobRecoveryInput:
    return JobRecoveryInput(
        job_id=str(job_row["id"]),
        job_version=int(job_row["job_version"]),
        dedupe_key=str(job_row["dedupe_key"] or ""),
        state=TaskState(job_row["task_state"]).value,
        lease_expires_at=(
            _as_utc_datetime(current_item["lease_expires_at"])
            if current_item is not None and current_item.get("lease_expires_at") is not None
            else None
        ),
        heartbeat_at=(
            _as_utc_datetime(current_item["heartbeat_at"])
            if current_item is not None and current_item.get("heartbeat_at") is not None
            else None
        ),
        business_result_written=_has_persisted_final_result(connection, job_row=job_row),
        user_action_materialized=_user_action_materialized(
            connection,
            job_row=job_row,
            current_item=current_item,
        ),
        blocked_item_is_current=_blocked_item_is_current(
            job_row=job_row,
            current_item=current_item,
        ),
    )


def _has_persisted_final_result(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
) -> bool:
    invoice_row = _load_invoice_row_for_job(connection, job_row=job_row)
    if invoice_row is None or invoice_row["confirmation_status"] != "confirmed":
        return False

    record_row = connection.execute(
        select(ocr_invoice_records.c.id).where(
            ocr_invoice_records.c.company_id == job_row["company_id"],
            ocr_invoice_records.c.source_file_id == job_row["business_ref_id"],
            ocr_invoice_records.c.job_id == job_row["id"],
        )
    ).first()
    if record_row is None:
        return False

    open_work_item = connection.execute(
        select(work_items.c.id).where(
            work_items.c.job_id == job_row["id"],
            work_items.c.closed_at.is_(None),
        )
    ).first()
    return open_work_item is None


def _user_action_materialized(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    current_item: RowMapping | dict[str, Any] | None,
) -> bool:
    if (
        TaskState(job_row["task_state"]) is not TaskState.REQUIRES_USER_ACTION
        or current_item is None
        or current_item.get("blocked_action_type") != RequiredActionType.UPLOAD_MISSING_FILE.value
    ):
        return False

    source_file_row = connection.execute(
        select(source_files.c.updated_at).where(
            source_files.c.company_id == job_row["company_id"],
            source_files.c.id == job_row["business_ref_id"],
        )
    ).mappings().one_or_none()
    if source_file_row is None:
        return False

    blocker_updated_at = _as_utc_datetime(current_item.get("updated_at"))
    source_file_updated_at = _as_utc_datetime(source_file_row["updated_at"])
    if blocker_updated_at is None or source_file_updated_at is None:
        return False
    return source_file_updated_at > blocker_updated_at


def _blocked_item_is_current(
    *,
    job_row: RowMapping | dict[str, Any],
    current_item: RowMapping | dict[str, Any] | None,
) -> bool:
    if current_item is None or job_row["current_job_item_id"] is None:
        return False
    return (
        str(job_row["current_job_item_id"]) == str(current_item["id"])
        and int(current_item["job_version"]) == int(job_row["job_version"])
    )


def _load_invoice_row_for_job(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
) -> RowMapping | None:
    return connection.execute(
        select(invoices).where(
            invoices.c.company_id == job_row["company_id"],
            invoices.c.source_file_id == job_row["business_ref_id"],
        )
    ).mappings().one_or_none()


def _resolved_verification_status_for_recovery(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
) -> VerificationStatus:
    invoice_row = _load_invoice_row_for_job(connection, job_row=job_row)
    if invoice_row is not None:
        return VerificationStatus(invoice_row["verification_status"])
    return VerificationStatus(job_row["verification_status"])


def _load_latest_completion_notification_for_recovery(
    connection: Connection,
    *,
    job_id: str,
) -> RowMapping | None:
    return connection.execute(
        select(notifications.c.id, notifications.c.summary)
        .where(
            notifications.c.job_id == job_id,
            notifications.c.event_type.in_(("completed", "completed_with_warning")),
        )
        .order_by(notifications.c.created_at.desc())
    ).mappings().first()


def _completion_summary_for_recovery(
    connection: Connection,
    *,
    job_id: str,
    verification_status: VerificationStatus,
) -> str:
    notification_row = _load_latest_completion_notification_for_recovery(
        connection,
        job_id=job_id,
    )
    if notification_row is not None and notification_row["summary"]:
        return str(notification_row["summary"])

    if verification_status is VerificationStatus.WARN:
        return "invoice OCR completed with warning"
    if verification_status is VerificationStatus.FAIL:
        return "invoice OCR completed but result requires follow-up"
    return "invoice OCR completed"


def _completion_event_type_for_recovery(
    verification_status: VerificationStatus,
) -> str:
    if verification_status is VerificationStatus.WARN:
        return "completed_with_warning"
    return "completed"


def _ensure_completion_notification_for_recovery(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    verification_status: VerificationStatus,
    summary: str,
) -> None:
    if _load_latest_completion_notification_for_recovery(
        connection,
        job_id=str(job_row["id"]),
    ) is not None:
        return

    object_type, object_id = _notification_target_for_job(
        connection,
        company_id=str(job_row["company_id"]),
        source_file_id=str(job_row["business_ref_id"]),
    )
    _insert_notification(
        connection,
        job_id=str(job_row["id"]),
        company_id=str(job_row["company_id"]),
        recipient_id=str(job_row["initiator_id"]),
        channel=Channel(job_row["source_channel"]),
        event_type=_completion_event_type_for_recovery(verification_status),
        task_state=TaskState.SUCCEEDED,
        object_type=object_type,
        object_id=object_id,
        summary=summary,
        required_actor_role=None,
        next_action=None,
        deadline_at=None,
        deeplink_url=_build_deeplink(str(job_row["id"])),
    )

def _load_job_row(connection: Connection, job_id: str) -> RowMapping:
    return connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()


def _converge_job_for_mutation(
    connection: Connection,
    *,
    job_id: str,
    now: datetime,
) -> dict[str, Any]:
    current_job = _converge_job_row(connection, _load_job_row(connection, job_id), now=now)
    if (
        bool(current_job["cancel_requested"])
        and TaskState(current_job["task_state"]) is TaskState.RUNNING
    ):
        current_job = _cancel_job(
            connection,
            job_row=current_job,
            now=now,
            actor_id=str(current_job["cancel_requested_by"] or current_job["initiator_id"]),
        )
    return current_job


def _converge_job_row(
    connection: Connection,
    job_row: RowMapping | dict[str, Any],
    *,
    now: datetime,
) -> dict[str, Any]:
    current_job = dict(job_row)
    task_state = TaskState(current_job["task_state"])
    if task_state in _TERMINAL_TASK_STATES:
        return current_job

    if current_job["superseded_by_job_id"]:
        return _expire_job(
            connection,
            job_row=current_job,
            now=now,
            reason=EXPIRED_REASON_SUPERSEDED_BY_NEWER_VERSION,
        )

    if task_state is TaskState.REQUIRES_USER_ACTION and _is_past_due(
        current_job["deadline_at"], now
    ):
        return _expire_job(
            connection,
            job_row=current_job,
            now=now,
            reason=EXPIRED_REASON_USER_ACTION_DEADLINE_EXCEEDED,
        )

    if task_state is TaskState.RUNNING:
        return _recover_running_job(connection, job_row=current_job, now=now)
    if task_state is TaskState.QUEUED:
        return _recover_queued_job(connection, job_row=current_job, now=now)
    if task_state is TaskState.REQUIRES_USER_ACTION:
        return _recover_requires_user_action_job(connection, job_row=current_job, now=now)

    return current_job


def _recover_running_job(
    connection: Connection,
    *,
    job_row: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    item_map = _load_job_item_map(connection, str(job_row["id"]))
    parse_item = item_map.get("parse_document")
    if parse_item is None:
        return job_row

    recovery_outcome = recover_job(
        _build_job_recovery_input(
            connection,
            job_row=job_row,
            current_item=parse_item,
        ),
        now=now,
    )
    if recovery_outcome.decision == "resume_running":
        return job_row
    if recovery_outcome.decision == "converge_succeeded":
        return _converge_job_to_succeeded(connection, job_row=job_row, now=now)

    if bool(job_row["cancel_requested"]):
        return _cancel_job(
            connection,
            job_row=job_row,
            now=now,
            actor_id=str(job_row["cancel_requested_by"] or job_row["initiator_id"]),
        )

    if bool(job_row["retryable"]) and int(job_row["attempt_count"]) < int(job_row["max_attempts"]):
        connection.execute(
            update(job_items)
            .where(job_items.c.id == parse_item["id"])
            .values(
                task_state=TaskState.QUEUED.value,
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=None,
                last_error=TIMEOUT_REASON_LEASE_EXPIRED,
                updated_at=now,
            )
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_row["id"])
            .values(
                task_state=TaskState.QUEUED.value,
                current_job_item_id=parse_item["id"],
                latest_message="invoice OCR retry queued",
                failure_reason=None,
                timeout_reason=None,
                updated_at=now,
            )
        )
        return dict(_load_job_row(connection, str(job_row["id"])))

    return _fail_job(
        connection,
        job_row=job_row,
        now=now,
        reason=TIMEOUT_REASON_LEASE_EXPIRED,
        timeout_reason=TIMEOUT_REASON_LEASE_EXPIRED,
    )


def _recover_queued_job(
    connection: Connection,
    *,
    job_row: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    recovery_outcome = recover_job(
        _build_job_recovery_input(
            connection,
            job_row=job_row,
            current_item=None,
        ),
        now=now,
    )
    if recovery_outcome.decision == "converge_succeeded":
        return _converge_job_to_succeeded(connection, job_row=job_row, now=now)
    return job_row


def _recover_requires_user_action_job(
    connection: Connection,
    *,
    job_row: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    item_map = _load_job_item_map(connection, str(job_row["id"]))
    checker_item = item_map.get("run_checker")
    parse_item = item_map.get("parse_document")
    if checker_item is None or parse_item is None:
        return job_row

    recovery_outcome = recover_job(
        _build_job_recovery_input(
            connection,
            job_row=job_row,
            current_item=checker_item,
        ),
        now=now,
    )
    if recovery_outcome.decision != "requeue_keep_identity":
        return job_row

    _close_open_work_items(connection, job_id=str(job_row["id"]), now=now)
    connection.execute(
        update(job_items)
        .where(job_items.c.id == checker_item["id"])
        .values(
            task_state=TaskState.PENDING.value,
            blocked_action_type=None,
            action_token=None,
            action_expires_at=None,
            finished_at=None,
            updated_at=now,
        )
    )
    connection.execute(
        update(job_items)
        .where(job_items.c.id == parse_item["id"])
        .values(
            task_state=TaskState.QUEUED.value,
            lease_owner=None,
            lease_expires_at=None,
            heartbeat_at=None,
            last_error=None,
            finished_at=None,
            updated_at=now,
        )
    )
    connection.execute(
        update(jobs)
        .where(jobs.c.id == job_row["id"])
        .values(
            task_state=TaskState.QUEUED.value,
            verification_status=VerificationStatus.PENDING.value,
            current_job_item_id=parse_item["id"],
            latest_message="invoice OCR retry queued",
            required_actor_role=None,
            required_actor_ref=None,
            deadline_at=None,
            failure_reason=None,
            timeout_reason=None,
            updated_at=now,
        )
    )
    return dict(_load_job_row(connection, str(job_row["id"])))


def _converge_job_to_succeeded(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    current_job = dict(job_row)
    item_map = _load_job_item_map(connection, str(current_job["id"]))
    parse_item = item_map.get("parse_document")
    checker_item = item_map.get("run_checker")
    persist_item = item_map.get("persist_result")
    publish_item = item_map.get("publish_notification")
    publish_item_id = (
        str(publish_item["id"]) if publish_item is not None else current_job["current_job_item_id"]
    )
    verification_status = _resolved_verification_status_for_recovery(
        connection,
        job_row=current_job,
    )
    latest_message = _completion_summary_for_recovery(
        connection,
        job_id=str(current_job["id"]),
        verification_status=verification_status,
    )
    _ensure_completion_notification_for_recovery(
        connection,
        job_row=current_job,
        verification_status=verification_status,
        summary=latest_message,
    )

    if parse_item is not None:
        connection.execute(
            update(job_items)
            .where(job_items.c.id == parse_item["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=None,
                last_error=None,
                finished_at=func.coalesce(job_items.c.finished_at, now),
                updated_at=now,
            )
        )
    if checker_item is not None:
        connection.execute(
            update(job_items)
            .where(job_items.c.id == checker_item["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                blocked_action_type=None,
                action_token=None,
                action_expires_at=None,
                finished_at=func.coalesce(job_items.c.finished_at, now),
                updated_at=now,
            )
        )
    if persist_item is not None:
        connection.execute(
            update(job_items)
            .where(job_items.c.id == persist_item["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                finished_at=func.coalesce(job_items.c.finished_at, now),
                updated_at=now,
            )
        )
    if publish_item is not None:
        connection.execute(
            update(job_items)
            .where(job_items.c.id == publish_item["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                finished_at=func.coalesce(job_items.c.finished_at, now),
                updated_at=now,
            )
        )

    connection.execute(
        update(jobs)
        .where(jobs.c.id == current_job["id"])
        .values(
            task_state=TaskState.SUCCEEDED.value,
            verification_status=verification_status.value,
            current_job_item_id=publish_item_id,
            latest_message=latest_message,
            required_actor_role=None,
            required_actor_ref=None,
            deadline_at=None,
            failure_reason=None,
            timeout_reason=None,
            finished_at=func.coalesce(jobs.c.finished_at, now),
            updated_at=now,
        )
    )
    return dict(_load_job_row(connection, str(current_job["id"])))


def _cancel_job(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    now: datetime,
    actor_id: str,
) -> dict[str, Any]:
    current_job = dict(job_row)
    current_item_id = current_job.get("current_job_item_id")
    if current_item_id is not None:
        _transition_current_job_item(
            connection,
            current_item_id=str(current_item_id),
            task_state=TaskState.CANCELLED,
            now=now,
        )
    _close_open_work_items(connection, job_id=str(current_job["id"]), now=now)
    object_type, object_id = _notification_target_for_job(
        connection,
        company_id=str(current_job["company_id"]),
        source_file_id=str(current_job["business_ref_id"]),
    )
    _insert_notification(
        connection,
        job_id=str(current_job["id"]),
        company_id=str(current_job["company_id"]),
        recipient_id=str(current_job["initiator_id"]),
        channel=Channel(current_job["source_channel"]),
        event_type="cancelled",
        task_state=TaskState.CANCELLED,
        object_type=object_type,
        object_id=object_id,
        summary="invoice OCR task cancelled",
        required_actor_role=None,
        next_action=None,
        deadline_at=None,
        deeplink_url=_build_deeplink(str(current_job["id"])),
    )
    _insert_audit_log(
        connection,
        company_id=str(current_job["company_id"]),
        actor_id=actor_id,
        actor_role=None,
        action="job.cancelled",
        object_type="job",
        object_id=str(current_job["id"]),
        request_source=_request_source_for_source_channel(SourceChannel(current_job["source_channel"])),
        job_id=str(current_job["id"]),
        reason="job_cancelled",
        created_at=now,
    )
    connection.execute(
        update(jobs)
        .where(jobs.c.id == current_job["id"])
        .values(
            task_state=TaskState.CANCELLED.value,
            cancel_requested=True,
            cancel_requested_by=actor_id,
            required_actor_role=None,
            required_actor_ref=None,
            latest_message="invoice OCR task cancelled",
            finished_at=now,
            updated_at=now,
        )
    )
    return dict(_load_job_row(connection, str(current_job["id"])))


def _expire_job(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    now: datetime,
    reason: str,
) -> dict[str, Any]:
    current_job = dict(job_row)
    current_item_id = current_job.get("current_job_item_id")
    if current_item_id is not None:
        _transition_current_job_item(
            connection,
            current_item_id=str(current_item_id),
            task_state=TaskState.EXPIRED,
            now=now,
        )
    _close_open_work_items(connection, job_id=str(current_job["id"]), now=now)
    object_type, object_id = _notification_target_for_job(
        connection,
        company_id=str(current_job["company_id"]),
        source_file_id=str(current_job["business_ref_id"]),
    )
    _insert_notification(
        connection,
        job_id=str(current_job["id"]),
        company_id=str(current_job["company_id"]),
        recipient_id=str(current_job["initiator_id"]),
        channel=Channel(current_job["source_channel"]),
        event_type="expired",
        task_state=TaskState.EXPIRED,
        object_type=object_type,
        object_id=object_id,
        summary="invoice OCR task expired",
        required_actor_role=None,
        next_action=None,
        deadline_at=None,
        deeplink_url=_build_deeplink(str(current_job["id"])),
    )
    _insert_audit_log(
        connection,
        company_id=str(current_job["company_id"]),
        actor_id=str(current_job["initiator_id"]),
        actor_role=None,
        action="job.expired",
        object_type="job",
        object_id=str(current_job["id"]),
        request_source=_request_source_for_source_channel(SourceChannel(current_job["source_channel"])),
        job_id=str(current_job["id"]),
        reason=reason,
        created_at=now,
    )
    connection.execute(
        update(jobs)
        .where(jobs.c.id == current_job["id"])
        .values(
            task_state=TaskState.EXPIRED.value,
            expired_reason=reason,
            required_actor_role=None,
            required_actor_ref=None,
            deadline_at=None,
            latest_message="invoice OCR task expired",
            finished_at=now,
            updated_at=now,
        )
    )
    return dict(_load_job_row(connection, str(current_job["id"])))


def _fail_job(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    now: datetime,
    reason: str,
    timeout_reason: str | None = None,
) -> dict[str, Any]:
    current_job = dict(job_row)
    item_map = _load_job_item_map(connection, str(current_job["id"]))
    parse_item = item_map["parse_document"]
    connection.execute(
        update(job_items)
        .where(job_items.c.id == parse_item["id"])
        .values(
            task_state=TaskState.FAILED.value,
            finished_at=now,
            lease_owner=None,
            lease_expires_at=None,
            last_error=reason,
            updated_at=now,
        )
    )
    _close_open_work_items(connection, job_id=str(current_job["id"]), now=now)
    object_type, object_id = _notification_target_for_job(
        connection,
        company_id=str(current_job["company_id"]),
        source_file_id=str(current_job["business_ref_id"]),
    )
    _insert_notification(
        connection,
        job_id=str(current_job["id"]),
        company_id=str(current_job["company_id"]),
        recipient_id=str(current_job["initiator_id"]),
        channel=Channel(current_job["source_channel"]),
        event_type="failed",
        task_state=TaskState.FAILED,
        object_type=object_type,
        object_id=object_id,
        summary=reason,
        required_actor_role=None,
        next_action=None,
        deadline_at=None,
        deeplink_url=_build_deeplink(str(current_job["id"])),
    )
    _insert_audit_log(
        connection,
        company_id=str(current_job["company_id"]),
        actor_id=str(current_job["initiator_id"]),
        actor_role=None,
        action="job.failed",
        object_type="job",
        object_id=str(current_job["id"]),
        request_source=_request_source_for_source_channel(SourceChannel(current_job["source_channel"])),
        job_id=str(current_job["id"]),
        reason=reason,
        created_at=now,
    )
    connection.execute(
        update(jobs)
        .where(jobs.c.id == current_job["id"])
        .values(
            task_state=TaskState.FAILED.value,
            failure_reason=reason,
            timeout_reason=timeout_reason,
            required_actor_role=None,
            required_actor_ref=None,
            finished_at=now,
            updated_at=now,
        )
    )
    return dict(_load_job_row(connection, str(current_job["id"])))


def _transition_current_job_item(
    connection: Connection,
    *,
    current_item_id: str,
    task_state: TaskState,
    now: datetime,
) -> None:
    connection.execute(
        update(job_items)
        .where(job_items.c.id == current_item_id)
        .values(
            task_state=task_state.value,
            blocked_action_type=None,
            action_token=None,
            action_expires_at=None,
            lease_owner=None,
            lease_expires_at=None,
            finished_at=now,
            updated_at=now,
        )
    )


def _close_open_work_items(
    connection: Connection,
    *,
    job_id: str,
    now: datetime,
) -> None:
    connection.execute(
        update(work_items)
        .where(work_items.c.job_id == job_id, work_items.c.closed_at.is_(None))
        .values(closed_at=now, updated_at=now)
    )


def _notification_target_for_job(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
) -> tuple[str, str]:
    invoice_row = connection.execute(
        select(invoices.c.id).where(
            invoices.c.company_id == company_id,
            invoices.c.source_file_id == source_file_id,
        )
    ).mappings().one_or_none()
    if invoice_row is None:
        return OCR_BUSINESS_REF_TYPE, source_file_id
    return "invoice", str(invoice_row["id"])


def _is_past_due(value: datetime | str | None, now: datetime) -> bool:
    parsed = _as_utc_datetime(value)
    return parsed is not None and parsed < now


def _build_job_status_flags(job_row: RowMapping | dict[str, Any]) -> dict[str, Any]:
    task_state = TaskState(job_row["task_state"])
    expired_reason = str(job_row["expired_reason"]) if job_row["expired_reason"] else None
    superseded_by_job_id = (
        str(job_row["superseded_by_job_id"]) if job_row["superseded_by_job_id"] else None
    )
    cancel_requested_by = (
        str(job_row["cancel_requested_by"]) if job_row["cancel_requested_by"] else None
    )
    is_expired = task_state is TaskState.EXPIRED
    is_superseded = (
        superseded_by_job_id is not None
        or expired_reason == EXPIRED_REASON_SUPERSEDED_BY_NEWER_VERSION
    )

    stale_reason: str | None = None
    if is_superseded:
        stale_reason = "superseded"
    elif task_state is TaskState.EXPIRED:
        stale_reason = "expired"
    elif task_state is TaskState.CANCELLED:
        stale_reason = "cancelled"

    return {
        "is_expired": is_expired,
        "is_superseded": is_superseded,
        "is_stale": stale_reason is not None,
        "stale_reason": stale_reason,
        "expired_reason": expired_reason,
        "superseded_by_job_id": superseded_by_job_id,
        "cancel_requested": bool(job_row["cancel_requested"]),
        "cancel_requested_by": cancel_requested_by,
    }


def _load_required_action_rows(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    action_type: RequiredActionType,
    errors: _RequiredActionErrorSet,
) -> tuple[dict[str, Any], dict[str, Any], RowMapping, RowMapping]:
    stale_error: RequiredActionNotFoundError | None = None
    job_rows = connection.execute(
        select(jobs).where(
            jobs.c.company_id == company_id,
            jobs.c.job_type == OCR_JOB_TYPE,
            jobs.c.business_ref_id == source_file_id,
        ).order_by(jobs.c.created_at.desc())
    ).mappings().all()
    now = _utc_now()
    for raw_job_row in job_rows:
        job_row = _converge_job_row(connection, raw_job_row, now=now)
        task_state = TaskState(job_row["task_state"])
        if task_state is TaskState.REQUIRES_USER_ACTION:
            item_map = _load_job_item_map(connection, job_row["id"])
            checker_item = item_map["run_checker"]
            if checker_item["blocked_action_type"] != action_type.value:
                continue

            invoice_row = connection.execute(
                select(invoices).where(
                    invoices.c.company_id == company_id,
                    invoices.c.source_file_id == source_file_id,
                )
            ).mappings().one()
            work_item_row = connection.execute(
                select(work_items).where(
                    work_items.c.job_id == job_row["id"],
                    work_items.c.required_action_type == action_type.value,
                    work_items.c.closed_at.is_(None),
                )
            ).mappings().one()
            return job_row, checker_item, invoice_row, work_item_row

        if _job_has_required_action(
            connection,
            job_id=str(job_row["id"]),
            action_type=action_type,
        ):
            stale_error = _build_required_action_stale_error(
                job_row=job_row,
                source_file_id=source_file_id,
                action_type=action_type,
                errors=errors,
            )
            if stale_error is not None:
                break

    if stale_error is not None:
        raise stale_error

    raise errors.not_found(
        f"{action_type.value} action not found for source_file_id={source_file_id}"
    )


def _job_has_required_action(
    connection: Connection,
    *,
    job_id: str,
    action_type: RequiredActionType,
) -> bool:
    row = connection.execute(
        select(work_items.c.id).where(
            work_items.c.job_id == job_id,
            work_items.c.required_action_type == action_type.value,
        )
    ).first()
    return row is not None


def _build_required_action_stale_error(
    *,
    job_row: dict[str, Any],
    source_file_id: str,
    action_type: RequiredActionType,
    errors: _RequiredActionErrorSet,
) -> RequiredActionNotFoundError | None:
    action_name = action_type.value
    task_state = TaskState(job_row["task_state"])
    if task_state is TaskState.EXPIRED:
        if job_row["expired_reason"] == EXPIRED_REASON_SUPERSEDED_BY_NEWER_VERSION:
            return errors.stale(
                f"{action_name} action stale for source_file_id={source_file_id}"
            )
        return errors.expired(
            f"{action_name} action expired for source_file_id={source_file_id}"
        )
    if task_state is TaskState.CANCELLED:
        return errors.cancelled(
            f"{action_name} action cancelled for source_file_id={source_file_id}"
        )
    return None
