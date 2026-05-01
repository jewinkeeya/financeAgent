from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.infra.database import get_engine
from keeya_domain import (
    RequiredActionType,
    SourceChannel,
    TaskState,
    VerificationStatus,
)
from migrations.schema import (
    job_items,
    jobs,
    work_items,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    OCR_JOB_TYPE,
    ConfirmFieldsResolution,
    OcrTaskNotFoundError,
    OcrTaskSummary,
)
from .recovery import (
    _build_job_status_flags,
    _converge_job_row,
)
from .storage import (
    _latest_message_version,
    _load_latest_employee_resolution_payload,
)
from .value_helpers import (
    _build_ocr_action_object_version,
    _isoformat,
    _utc_now,
)


def get_ocr_task_summary(*, company_id: str, job_id: str) -> OcrTaskSummary:
    engine = get_engine()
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
        current_job = _converge_job_row(connection, job_row, now=_utc_now())
        return _build_ocr_task_summary(connection, current_job)


def _build_confirm_fields_resolution(
    job_row: RowMapping | dict[str, Any],
) -> ConfirmFieldsResolution:
    return ConfirmFieldsResolution(
        job_id=str(job_row["id"]),
        company_id=str(job_row["company_id"]),
        source_file_id=str(job_row["business_ref_id"]),
        source_channel=SourceChannel(job_row["source_channel"]),
        task_state=TaskState(job_row["task_state"]),
        verification_status=VerificationStatus(job_row["verification_status"]),
        created_at=_isoformat(job_row["created_at"]),
    )


def _build_ocr_task_summary(
    connection: Connection,
    job_row: RowMapping | dict[str, Any],
) -> OcrTaskSummary:
    current_job = dict(job_row)
    open_work_item = connection.execute(
        select(work_items).where(
            work_items.c.job_id == current_job["id"],
            work_items.c.closed_at.is_(None),
        )
    ).mappings().one_or_none()
    current_item: RowMapping | None = None
    if current_job["current_job_item_id"] is not None:
        current_item = connection.execute(
            select(job_items).where(job_items.c.id == current_job["current_job_item_id"])
        ).mappings().one_or_none()

    required_action_value: str | None = None
    if open_work_item is not None:
        required_action_value = open_work_item["required_action_type"]
    elif current_item is not None:
        required_action_value = current_item["blocked_action_type"]

    action_token: str | None = None
    action_expires_at: str | None = None
    if (
        current_item is not None
        and TaskState(current_job["task_state"]) is TaskState.REQUIRES_USER_ACTION
    ):
        action_token = str(current_item["action_token"]) if current_item["action_token"] else None
        if current_item["action_expires_at"] is not None:
            action_expires_at = _isoformat(current_item["action_expires_at"])

    current_job_item_id = (
        str(current_job["current_job_item_id"])
        if current_job["current_job_item_id"] is not None
        else None
    )
    message_version = _latest_message_version(connection, str(current_job["id"]))
    object_version = (
        _build_ocr_action_object_version(
            job_id=str(current_job["id"]),
            job_item_id=str(current_item["id"]),
            job_version=int(current_job["job_version"]),
            message_version=message_version,
        )
        if current_item is not None and current_job_item_id is not None
        else None
    )
    status_flags = _build_job_status_flags(current_job)
    return OcrTaskSummary(
        job_id=str(current_job["id"]),
        job_type=str(current_job["job_type"]),
        task_state=TaskState(current_job["task_state"]),
        verification_status=VerificationStatus(current_job["verification_status"]),
        required_action_type=(
            RequiredActionType(required_action_value)
            if required_action_value is not None
            else None
        ),
        business_ref_type=str(current_job["business_ref_type"]),
        business_ref_id=str(current_job["business_ref_id"]),
        job_version=int(current_job["job_version"]),
        message_version=message_version,
        action_token=action_token,
        action_expires_at=action_expires_at,
        current_job_item_id=current_job_item_id,
        object_version=object_version,
        required_actor_role=(
            str(current_job["required_actor_role"])
            if current_job["required_actor_role"] is not None
            else None
        ),
        is_expired=status_flags["is_expired"],
        is_superseded=status_flags["is_superseded"],
        is_stale=status_flags["is_stale"],
        stale_reason=status_flags["stale_reason"],
        expired_reason=status_flags["expired_reason"],
        superseded_by_job_id=status_flags["superseded_by_job_id"],
        cancel_requested=status_flags["cancel_requested"],
        cancel_requested_by=status_flags["cancel_requested_by"],
        employee_resolution_payload=_load_latest_employee_resolution_payload(
            connection,
            company_id=str(current_job["company_id"]),
            job_id=str(current_job["id"]),
        ),
    )
