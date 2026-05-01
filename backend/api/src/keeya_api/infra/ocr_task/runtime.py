from __future__ import annotations

from datetime import timedelta

from sqlalchemy import Select, func, select, update

from keeya_api.infra.database import get_engine
from keeya_domain import (
    SourceChannel,
    TaskState,
)
from migrations.schema import (
    job_items,
    jobs,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    _TERMINAL_TASK_STATES,
    OCR_JOB_TYPE,
    OCR_LEASE_TTL_SECONDS,
    OcrJobRecord,
    OcrTaskNotFoundError,
)
from .recovery import (
    _cancel_job,
    _converge_job_for_mutation,
    _converge_job_row,
)
from .storage import (
    _insert_audit_log,
    _load_job_item_map,
    _row_to_job_record,
)
from .value_helpers import (
    _request_source_for_source_channel,
    _utc_now,
)


def get_next_queued_job(job_id: str | None = None) -> OcrJobRecord | None:
    engine = get_engine()
    with engine.begin() as connection:
        now = _utc_now()
        recovery_statement: Select[tuple[object, ...]] = select(jobs).where(
            jobs.c.job_type == OCR_JOB_TYPE,
            jobs.c.task_state.in_(
                (
                    TaskState.RUNNING.value,
                    TaskState.QUEUED.value,
                    TaskState.REQUIRES_USER_ACTION.value,
                )
            ),
        )
        if job_id is not None:
            recovery_statement = recovery_statement.where(jobs.c.id == job_id)
        recoverable_rows = connection.execute(recovery_statement).mappings().all()
        for recoverable_row in recoverable_rows:
            _converge_job_row(connection, recoverable_row, now=now)

        statement: Select[tuple[object, ...]] = select(jobs).where(
            jobs.c.job_type == OCR_JOB_TYPE,
            jobs.c.task_state == TaskState.QUEUED.value,
        )
        if job_id is not None:
            statement = statement.where(jobs.c.id == job_id)
        row = connection.execute(statement.order_by(jobs.c.created_at)).mappings().first()
        if row is None:
            return None
        return _row_to_job_record(row)


def mark_job_running(job_id: str) -> OcrJobRecord:
    engine = get_engine()
    now = _utc_now()
    lease_expires_at = now + timedelta(seconds=OCR_LEASE_TTL_SECONDS)
    with engine.begin() as connection:
        current_job = _converge_job_for_mutation(connection, job_id=job_id, now=now)
        if TaskState(current_job["task_state"]) is not TaskState.QUEUED:
            return _row_to_job_record(current_job)

        item_map = _load_job_item_map(connection, job_id)
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["prepare_input"]["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                started_at=now,
                finished_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["parse_document"]["id"])
            .values(
                task_state=TaskState.RUNNING.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                attempt_count=job_items.c.attempt_count + 1,
                lease_owner=job_id,
                lease_expires_at=lease_expires_at,
                heartbeat_at=now,
                last_error=None,
                updated_at=now,
            )
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                task_state=TaskState.RUNNING.value,
                current_job_item_id=item_map["parse_document"]["id"],
                latest_message="invoice OCR processing",
                attempt_count=jobs.c.attempt_count + 1,
                failure_reason=None,
                timeout_reason=None,
                started_at=func.coalesce(jobs.c.started_at, now),
                updated_at=now,
            )
        )
        row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
        return _row_to_job_record(row)


def request_job_cancel(
    *,
    company_id: str,
    job_id: str,
    actor_id: str,
) -> OcrJobRecord:
    engine = get_engine()
    now = _utc_now()
    with engine.begin() as connection:
        job_row = connection.execute(
            select(jobs).where(
                jobs.c.company_id == company_id,
                jobs.c.id == job_id,
                jobs.c.job_type == OCR_JOB_TYPE,
            )
        ).mappings().one_or_none()
        if job_row is None:
            raise OcrTaskNotFoundError(
                f"ocr task not found for company_id={company_id} job_id={job_id}"
            )

        current_job = _converge_job_row(connection, job_row, now=now)
        task_state = TaskState(current_job["task_state"])
        if task_state in _TERMINAL_TASK_STATES:
            return _row_to_job_record(current_job)

        if task_state is TaskState.RUNNING:
            if not bool(current_job["cancel_requested"]):
                connection.execute(
                    update(jobs)
                    .where(jobs.c.id == job_id)
                    .values(
                        cancel_requested=True,
                        cancel_requested_by=actor_id,
                        updated_at=now,
                    )
                )
                _insert_audit_log(
                    connection,
                    company_id=company_id,
                    actor_id=actor_id,
                    actor_role=None,
                    action="job.cancel_requested",
                    object_type="job",
                    object_id=job_id,
                    request_source=_request_source_for_source_channel(
                        SourceChannel(current_job["source_channel"])
                    ),
                    job_id=job_id,
                    reason="running_job_cancellation_requested",
                    created_at=now,
                )
            row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
            return _row_to_job_record(row)

        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                cancel_requested=True,
                cancel_requested_by=actor_id,
                updated_at=now,
            )
        )
        cancelled_row = _cancel_job(
            connection,
            job_row=connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one(),
            now=now,
            actor_id=actor_id,
        )
        return _row_to_job_record(cancelled_row)
