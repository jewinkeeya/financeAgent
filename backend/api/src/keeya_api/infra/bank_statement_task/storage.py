from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    select,
    update,
)
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.infra.task_notification_store import insert_task_notification
from keeya_domain import (
    BusinessState,
    Channel,
    RequestSource,
    RequiredActionType,
    ShellState,
    TaskState,
    VerificationStatus,
)
from keeya_domain.shared import SourceChannel
from migrations.schema import (
    audit_logs,
    job_items,
    jobs,
    work_items,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    BANK_STATEMENT_JOB_TYPE,
    BankStatementJobRecord,
    BankStatementTaskNotFoundError,
)
from .tables import (
    bank_statement_parse_records,
    record_metadata,
)
from .value_helpers import (
    _build_deeplink,
    _isoformat,
)


def _upsert_work_item(
    connection: Connection,
    *,
    company_id: str,
    job_id: str,
    source_file_id: str,
    summary: str,
    required_action_type: RequiredActionType,
    required_actor_role: str,
    required_actor_ref: str | None,
    deadline_at: datetime,
    now: datetime,
) -> None:
    existing = connection.execute(
        select(work_items).where(work_items.c.job_id == job_id)
    ).mappings().one_or_none()
    values: dict[str, Any] = {
        "company_id": company_id,
        "job_id": job_id,
        "object_type": "bank_statement_candidate",
        "object_id": source_file_id,
        "shell_state": ShellState.INBOX.value,
        "business_state": BusinessState.PENDING_FINANCE_REVIEW.value,
        "required_action_type": required_action_type.value,
        "assignee_user_id": required_actor_ref,
        "assignee_role": required_actor_role,
        "summary": summary,
        "deeplink_url": _build_deeplink(job_id),
        "deadline_at": deadline_at,
        "closed_at": None,
        "updated_at": now,
    }
    if existing is None:
        values["id"] = str(uuid4())
        values["created_at"] = now
        connection.execute(work_items.insert().values(**values))
        return
    connection.execute(update(work_items).where(work_items.c.id == existing["id"]).values(**values))


def _close_open_work_items(connection: Connection, *, job_id: str, now: datetime) -> None:
    connection.execute(
        update(work_items)
        .where(work_items.c.job_id == job_id, work_items.c.closed_at.is_(None))
        .values(closed_at=now, updated_at=now)
    )


def _ensure_candidate_table(connection: Connection) -> None:
    record_metadata.create_all(bind=connection, checkfirst=True)

def _load_job_item_map(connection: Connection, job_id: str) -> dict[str, dict[str, Any]]:
    rows = connection.execute(
        select(job_items).where(job_items.c.job_id == job_id)
    ).mappings().all()
    return {str(row["item_key"]): dict(row) for row in rows}


def _load_record_row(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
) -> RowMapping | None:
    return connection.execute(
        select(bank_statement_parse_records).where(
            bank_statement_parse_records.c.company_id == company_id,
            bank_statement_parse_records.c.source_file_id == source_file_id,
        )
    ).mappings().one_or_none()


def _load_job_row(connection: Connection, job_id: str) -> RowMapping:
    return connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()


def _load_company_job_row(
    connection: Connection,
    *,
    company_id: str,
    job_id: str,
) -> RowMapping:
    job_row = connection.execute(
        select(jobs).where(
            jobs.c.company_id == company_id,
            jobs.c.id == job_id,
            jobs.c.job_type == BANK_STATEMENT_JOB_TYPE,
        )
    ).mappings().one_or_none()
    if job_row is None:
        raise BankStatementTaskNotFoundError(
            f"bank statement task not found for company_id={company_id} job_id={job_id}"
        )
    return job_row


def _insert_notification(
    connection: Connection,
    *,
    job_id: str,
    company_id: str,
    recipient_id: str,
    channel: Channel,
    event_type: str,
    task_state: TaskState,
    object_type: str,
    object_id: str,
    summary: str,
    deeplink_url: str | None,
    deadline_at: datetime | None,
    next_action: str | None,
) -> None:
    # 银行流水任务只保留业务字段装配；通知主表和 log 的写入顺序、
    # message_version 递增和 dedupe_key 生成都由共享 store 处理，保证和 OCR、
    # classification 等任务流使用同一套 PRD 04 消息兼容语义。
    insert_task_notification(
        connection,
        job_id=job_id,
        company_id=company_id,
        recipient_id=recipient_id,
        channel=channel.value,
        event_type=event_type,
        job_type=BANK_STATEMENT_JOB_TYPE,
        task_state=task_state.value,
        object_type=object_type,
        object_id=object_id,
        summary=summary,
        required_actor_role=None,
        next_action=next_action,
        deeplink_url=deeplink_url,
        deadline_at=deadline_at,
    )


def _insert_audit_log(
    connection: Connection,
    *,
    company_id: str,
    actor_id: str,
    actor_role: str,
    action: str,
    object_type: str,
    object_id: str,
    request_source: RequestSource,
    job_id: str | None,
    reason: str | None,
    created_at: datetime,
) -> None:
    connection.execute(
        audit_logs.insert().values(
            id=str(uuid4()),
            company_id=company_id,
            actor_id=actor_id,
            actor_role=actor_role,
            action=action,
            object_type=object_type,
            object_id=object_id,
            request_source=request_source.value,
            job_id=job_id,
            reason=reason,
            created_at=created_at,
        )
    )


def _row_to_job_record(row: RowMapping | dict[str, Any]) -> BankStatementJobRecord:
    return BankStatementJobRecord(
        job_id=str(row["id"]),
        company_id=str(row["company_id"]),
        source_file_id=str(row["business_ref_id"]),
        source_channel=SourceChannel(row["source_channel"]),
        initiator_id=str(row["initiator_id"]),
        task_state=TaskState(row["task_state"]),
        verification_status=VerificationStatus(row["verification_status"]),
        created_at=_isoformat(row["created_at"]),
        current_job_item_id=str(row["current_job_item_id"]) if row["current_job_item_id"] else None,
    )
