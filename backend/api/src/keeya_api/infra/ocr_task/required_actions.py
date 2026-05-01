from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import null, select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.task_action_token_validator import (
    build_action_token_lifecycle_audit_reason,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.ocr_invoice_record_store import (
    ocr_invoice_records,
    upsert_ocr_invoice_record,
)
from keeya_api.infra.prd09_intake_store import project_confirmed_invoice_fields
from keeya_domain import (
    BusinessState,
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
    work_items,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .checksum_guard import (
    _is_ocr_checksum_canonical_owner,
)
from .models import (
    _CONFIRM_FIELDS_ACTION_ERRORS,
    _GENERIC_REQUIRED_ACTION_ERRORS,
    EXPIRED_REASON_SUPERSEDED_BY_NEWER_VERSION,
    OCR_JOB_TYPE,
    ConfirmFieldsActionConflictError,
    ConfirmFieldsActionNotFoundError,
    ConfirmFieldsResolution,
    PendingConfirmFieldsAction,
    PendingRequiredAction,
    RequiredActionConflictError,
    RequiredActionGuardResult,
    RequiredActionNotFoundError,
)
from .recovery import (
    _converge_job_row,
    _load_job_row,
    _load_required_action_rows,
)
from .storage import (
    _insert_audit_log,
    _insert_notification,
    _latest_message_version,
    _load_job_item_map,
)
from .summary import (
    _build_confirm_fields_resolution,
    _build_ocr_task_summary,
)
from .value_helpers import (
    _as_utc_datetime,
    _build_deeplink,
    _isoformat,
    _request_source_for_source_channel,
    _utc_now,
)


def guard_confirm_fields_action(
    *,
    company_id: str,
    source_file_id: str,
    actor_id: str,
    job_id: str,
    job_version: int,
    message_version: int,
    action_token: str,
    action_expires_at: str,
) -> RequiredActionGuardResult:
    return guard_required_action(
        company_id=company_id,
        source_file_id=source_file_id,
        actor_id=actor_id,
        action_type=RequiredActionType.CONFIRM_FIELDS,
        job_id=job_id,
        job_version=job_version,
        message_version=message_version,
        action_token=action_token,
        action_expires_at=action_expires_at,
    )


def guard_mark_invalid_action(
    *,
    company_id: str,
    source_file_id: str,
    actor_id: str,
    job_id: str,
    job_version: int,
    message_version: int,
    action_token: str,
    action_expires_at: str,
) -> RequiredActionGuardResult:
    return guard_required_action(
        company_id=company_id,
        source_file_id=source_file_id,
        actor_id=actor_id,
        action_type=RequiredActionType.MARK_INVALID,
        job_id=job_id,
        job_version=job_version,
        message_version=message_version,
        action_token=action_token,
        action_expires_at=action_expires_at,
    )


def guard_required_action(
    *,
    company_id: str,
    source_file_id: str,
    actor_id: str,
    action_type: RequiredActionType,
    job_id: str,
    job_version: int,
    message_version: int,
    action_token: str,
    action_expires_at: str,
) -> RequiredActionGuardResult:
    engine = get_engine()
    now = _utc_now()
    with engine.begin() as connection:
        job_row = (
            connection.execute(
                select(jobs).where(
                    jobs.c.company_id == company_id,
                    jobs.c.id == job_id,
                    jobs.c.job_type == OCR_JOB_TYPE,
                    jobs.c.business_ref_id == source_file_id,
                )
            )
            .mappings()
            .one_or_none()
        )
        if job_row is None:
            raise (
                ConfirmFieldsActionNotFoundError
                if action_type is RequiredActionType.CONFIRM_FIELDS
                else RequiredActionNotFoundError
            )(f"{action_type.value} action not found for source_file_id={source_file_id}")

        current_job = _converge_job_row(connection, job_row, now=now)
        item_map = _load_job_item_map(connection, str(current_job["id"]))
        checker_item = item_map.get("run_checker")
        if checker_item is None:
            raise (
                ConfirmFieldsActionNotFoundError
                if action_type is RequiredActionType.CONFIRM_FIELDS
                else RequiredActionNotFoundError
            )(f"{action_type.value} action not found for source_file_id={source_file_id}")

        summary = _build_ocr_task_summary(connection, current_job)
        current_job_version = int(current_job["job_version"])
        current_message_version = _latest_message_version(connection, str(current_job["id"]))
        current_action_token = (
            str(checker_item["action_token"]) if checker_item["action_token"] else None
        )
        current_action_expires_at_dt = _as_utc_datetime(checker_item["action_expires_at"])
        client_action_expires_at_dt = _as_utc_datetime(action_expires_at)
        current_action_expires_at = (
            _isoformat(current_action_expires_at_dt)
            if current_action_expires_at_dt is not None
            else None
        )
        client_action_expires_at_normalized = (
            _isoformat(client_action_expires_at_dt)
            if client_action_expires_at_dt is not None
            else None
        )
        current_task_state = TaskState(current_job["task_state"])

        if current_task_state is TaskState.SUCCEEDED:
            # 中文说明：旧实现把同 token 的成功重放当作幂等 latest-state 返回。
            # high-risk merge-plan 已收紧为一次性 token：业务结果已落库后，任何再次
            # 提交都必须 fail-closed，避免前端/Teams 自动重试误导调用方以为动作可复用。
            _insert_stale_action_audit_log(
                connection,
                company_id=company_id,
                actor_id=actor_id,
                actor_role=str(current_job["required_actor_role"])
                if current_job["required_actor_role"]
                else None,
                source_channel=SourceChannel(current_job["source_channel"]),
                job_id=str(current_job["id"]),
                reason_code="action_token_consumed",
                job_version=current_job_version,
                message_version=current_message_version,
            )
            raise _build_required_action_conflict(
                action_type=action_type,
                job_id=str(current_job["id"]),
                reason_code="action_token_consumed",
                job_version=current_job_version,
                message_version=current_message_version,
            )

        stale_reason_code = _guard_stale_reason_code(current_job)
        if stale_reason_code is not None:
            _insert_stale_action_audit_log(
                connection,
                company_id=company_id,
                actor_id=actor_id,
                actor_role=str(current_job["required_actor_role"])
                if current_job["required_actor_role"]
                else None,
                source_channel=SourceChannel(current_job["source_channel"]),
                job_id=str(current_job["id"]),
                reason_code=stale_reason_code,
                job_version=current_job_version,
                message_version=current_message_version,
            )
            raise _build_required_action_conflict(
                action_type=action_type,
                job_id=str(current_job["id"]),
                reason_code=stale_reason_code,
                job_version=current_job_version,
                message_version=current_message_version,
            )

        if current_job_version != job_version:
            _insert_stale_action_audit_log(
                connection,
                company_id=company_id,
                actor_id=actor_id,
                actor_role=str(current_job["required_actor_role"])
                if current_job["required_actor_role"]
                else None,
                source_channel=SourceChannel(current_job["source_channel"]),
                job_id=str(current_job["id"]),
                reason_code="job_version_mismatch",
                job_version=current_job_version,
                message_version=current_message_version,
            )
            raise _build_required_action_conflict(
                action_type=action_type,
                job_id=str(current_job["id"]),
                reason_code="job_version_mismatch",
                job_version=current_job_version,
                message_version=current_message_version,
            )

        if current_message_version != message_version:
            _insert_stale_action_audit_log(
                connection,
                company_id=company_id,
                actor_id=actor_id,
                actor_role=str(current_job["required_actor_role"])
                if current_job["required_actor_role"]
                else None,
                source_channel=SourceChannel(current_job["source_channel"]),
                job_id=str(current_job["id"]),
                reason_code="message_version_mismatch",
                job_version=current_job_version,
                message_version=current_message_version,
            )
            raise _build_required_action_conflict(
                action_type=action_type,
                job_id=str(current_job["id"]),
                reason_code="message_version_mismatch",
                job_version=current_job_version,
                message_version=current_message_version,
            )

        if client_action_expires_at_dt is not None and client_action_expires_at_dt < now:
            _insert_stale_action_audit_log(
                connection,
                company_id=company_id,
                actor_id=actor_id,
                actor_role=str(current_job["required_actor_role"])
                if current_job["required_actor_role"]
                else None,
                source_channel=SourceChannel(current_job["source_channel"]),
                job_id=str(current_job["id"]),
                reason_code="expired",
                job_version=current_job_version,
                message_version=current_message_version,
            )
            raise _build_required_action_conflict(
                action_type=action_type,
                job_id=str(current_job["id"]),
                reason_code="expired",
                job_version=current_job_version,
                message_version=current_message_version,
            )

        if (
            current_action_token != action_token
            or current_action_expires_at != client_action_expires_at_normalized
        ):
            _insert_stale_action_audit_log(
                connection,
                company_id=company_id,
                actor_id=actor_id,
                actor_role=str(current_job["required_actor_role"])
                if current_job["required_actor_role"]
                else None,
                source_channel=SourceChannel(current_job["source_channel"]),
                job_id=str(current_job["id"]),
                reason_code="action_token_mismatch",
                job_version=current_job_version,
                message_version=current_message_version,
            )
            raise _build_required_action_conflict(
                action_type=action_type,
                job_id=str(current_job["id"]),
                reason_code="action_token_mismatch",
                job_version=current_job_version,
                message_version=current_message_version,
            )

        # 只有 desktop-origin 且已经绑定具体责任人的动作需要校验 actor_id；
        # team_bot-origin 的 `mark_invalid` 目前没有具体 finance assignee，
        # 必须允许任一 finance desktop 继续接手。
        if (
            current_job["required_actor_ref"] is not None
            and str(current_job["required_actor_ref"]) != actor_id
        ):
            _insert_stale_action_audit_log(
                connection,
                company_id=company_id,
                actor_id=actor_id,
                actor_role=str(current_job["required_actor_role"])
                if current_job["required_actor_role"]
                else None,
                source_channel=SourceChannel(current_job["source_channel"]),
                job_id=str(current_job["id"]),
                reason_code="actor_mismatch",
                job_version=current_job_version,
                message_version=current_message_version,
            )
            raise _build_required_action_conflict(
                action_type=action_type,
                job_id=str(current_job["id"]),
                reason_code="actor_mismatch",
                job_version=current_job_version,
                message_version=current_message_version,
            )

        if current_task_state is not TaskState.REQUIRES_USER_ACTION:
            _insert_stale_action_audit_log(
                connection,
                company_id=company_id,
                actor_id=actor_id,
                actor_role=str(current_job["required_actor_role"])
                if current_job["required_actor_role"]
                else None,
                source_channel=SourceChannel(current_job["source_channel"]),
                job_id=str(current_job["id"]),
                reason_code="action_token_consumed",
                job_version=current_job_version,
                message_version=current_message_version,
            )
            raise _build_required_action_conflict(
                action_type=action_type,
                job_id=str(current_job["id"]),
                reason_code="action_token_consumed",
                job_version=current_job_version,
                message_version=current_message_version,
            )

        if checker_item["blocked_action_type"] != action_type.value:
            raise (
                ConfirmFieldsActionNotFoundError
                if action_type is RequiredActionType.CONFIRM_FIELDS
                else RequiredActionNotFoundError
            )(f"{action_type.value} action not found for source_file_id={source_file_id}")

        pending_action = PendingRequiredAction(
            job_id=str(current_job["id"]),
            company_id=str(current_job["company_id"]),
            source_file_id=str(current_job["business_ref_id"]),
            source_channel=SourceChannel(current_job["source_channel"]),
            job_version=current_job_version,
            message_version=current_message_version,
            action_token=current_action_token,
            action_expires_at=current_action_expires_at,
            required_action_type=action_type,
            task_state=current_task_state,
            verification_status=VerificationStatus(current_job["verification_status"]),
            created_at=_isoformat(current_job["created_at"]),
        )
        return RequiredActionGuardResult(
            disposition="executable",
            pending_action=pending_action,
            summary=summary,
        )


def get_pending_confirm_fields_action(
    *,
    company_id: str,
    source_file_id: str,
) -> PendingConfirmFieldsAction:
    pending_action = get_pending_required_action(
        company_id=company_id,
        source_file_id=source_file_id,
        action_type=RequiredActionType.CONFIRM_FIELDS,
    )
    return PendingConfirmFieldsAction(
        job_id=pending_action.job_id,
        company_id=pending_action.company_id,
        source_file_id=pending_action.source_file_id,
        source_channel=pending_action.source_channel,
        job_version=pending_action.job_version,
        message_version=pending_action.message_version,
        action_token=pending_action.action_token,
        action_expires_at=pending_action.action_expires_at,
        task_state=pending_action.task_state,
        verification_status=pending_action.verification_status,
        created_at=pending_action.created_at,
    )


def get_pending_required_action(
    *,
    company_id: str,
    source_file_id: str,
    action_type: RequiredActionType,
) -> PendingRequiredAction:
    engine = get_engine()
    pending_error: RequiredActionNotFoundError | None = None
    pending_action: PendingRequiredAction | None = None
    with engine.connect() as connection:
        with connection.begin():
            try:
                job_row, _checker_item, _invoice_row, _work_item_row = _load_required_action_rows(
                    connection,
                    company_id=company_id,
                    source_file_id=source_file_id,
                    action_type=action_type,
                    errors=(
                        _CONFIRM_FIELDS_ACTION_ERRORS
                        if action_type is RequiredActionType.CONFIRM_FIELDS
                        else _GENERIC_REQUIRED_ACTION_ERRORS
                    ),
                )
            except RequiredActionNotFoundError as exc:
                pending_error = exc
            else:
                pending_action = PendingRequiredAction(
                    job_id=str(job_row["id"]),
                    company_id=str(job_row["company_id"]),
                    source_file_id=str(job_row["business_ref_id"]),
                    source_channel=SourceChannel(job_row["source_channel"]),
                    job_version=int(job_row["job_version"]),
                    message_version=_latest_message_version(connection, str(job_row["id"])),
                    action_token=(
                        str(_checker_item["action_token"])
                        if _checker_item["action_token"] is not None
                        else None
                    ),
                    action_expires_at=(
                        _isoformat(_checker_item["action_expires_at"])
                        if _checker_item["action_expires_at"] is not None
                        else None
                    ),
                    required_action_type=action_type,
                    task_state=TaskState(job_row["task_state"]),
                    verification_status=VerificationStatus(job_row["verification_status"]),
                    created_at=_isoformat(job_row["created_at"]),
                )
    if pending_error is not None:
        raise pending_error
    assert pending_action is not None
    return pending_action


def resolve_confirm_fields(
    *,
    company_id: str,
    source_file_id: str,
    job_id: str,
    job_version: int,
    action_token: str,
    actor_id: str,
    confirmed_fields: dict[str, str | int | float | bool | None],
    persisted_confirmed_fields: dict[str, Any] | None = None,
    override_reason: str | None,
) -> ConfirmFieldsResolution:
    engine = get_engine()
    now = _utc_now()
    resolution: ConfirmFieldsResolution | None = None
    with engine.connect() as connection:
        with connection.begin():
            job_row = (
                connection.execute(
                    select(jobs).where(
                        jobs.c.company_id == company_id,
                        jobs.c.id == job_id,
                        jobs.c.job_type == OCR_JOB_TYPE,
                        jobs.c.business_ref_id == source_file_id,
                    )
                )
                .mappings()
                .one_or_none()
            )
            if job_row is None:
                raise ConfirmFieldsActionNotFoundError(
                    f"confirm_fields action not found for source_file_id={source_file_id}"
                )

            current_job = _converge_job_row(connection, job_row, now=now)
            item_map = _load_job_item_map(connection, str(current_job["id"]))
            checker_item = item_map["run_checker"]
            current_message_version = _latest_message_version(connection, str(current_job["id"]))

            if TaskState(current_job["task_state"]) is TaskState.SUCCEEDED:
                _insert_stale_action_audit_log(
                    connection,
                    company_id=company_id,
                    actor_id=actor_id,
                    actor_role="finance",
                    source_channel=SourceChannel(current_job["source_channel"]),
                    job_id=str(current_job["id"]),
                    reason_code="action_token_consumed",
                    job_version=int(current_job["job_version"]),
                    message_version=current_message_version,
                )
                raise _build_required_action_conflict(
                    action_type=RequiredActionType.CONFIRM_FIELDS,
                    job_id=str(current_job["id"]),
                    reason_code="action_token_consumed",
                    job_version=int(current_job["job_version"]),
                    message_version=current_message_version,
                )
            else:
                stale_reason_code = _guard_stale_reason_code(current_job)
                if stale_reason_code is not None:
                    _insert_stale_action_audit_log(
                        connection,
                        company_id=company_id,
                        actor_id=actor_id,
                        actor_role="finance",
                        source_channel=SourceChannel(current_job["source_channel"]),
                        job_id=str(current_job["id"]),
                        reason_code=stale_reason_code,
                        job_version=int(current_job["job_version"]),
                        message_version=current_message_version,
                    )
                    raise _build_required_action_conflict(
                        action_type=RequiredActionType.CONFIRM_FIELDS,
                        job_id=str(current_job["id"]),
                        reason_code=stale_reason_code,
                        job_version=int(current_job["job_version"]),
                        message_version=current_message_version,
                    )

                if int(current_job["job_version"]) != job_version:
                    _insert_stale_action_audit_log(
                        connection,
                        company_id=company_id,
                        actor_id=actor_id,
                        actor_role="finance",
                        source_channel=SourceChannel(current_job["source_channel"]),
                        job_id=str(current_job["id"]),
                        reason_code="job_version_mismatch",
                        job_version=int(current_job["job_version"]),
                        message_version=current_message_version,
                    )
                    raise _build_required_action_conflict(
                        action_type=RequiredActionType.CONFIRM_FIELDS,
                        job_id=str(current_job["id"]),
                        reason_code="job_version_mismatch",
                        job_version=int(current_job["job_version"]),
                        message_version=current_message_version,
                    )

                if not _is_ocr_checksum_canonical_owner(
                    connection,
                    company_id=company_id,
                    source_file_id=source_file_id,
                    job_id=str(current_job["id"]),
                ):
                    raise _build_required_action_conflict(
                        action_type=RequiredActionType.CONFIRM_FIELDS,
                        job_id=str(current_job["id"]),
                        reason_code="ocr_checksum_canonical_conflict",
                        job_version=int(current_job["job_version"]),
                        message_version=current_message_version,
                    )

                invoice_row = (
                    connection.execute(
                        select(invoices).where(
                            invoices.c.company_id == company_id,
                            invoices.c.source_file_id == source_file_id,
                        )
                    )
                    .mappings()
                    .one()
                )
                work_item_row = (
                    connection.execute(
                        select(work_items).where(
                            work_items.c.job_id == current_job["id"],
                            work_items.c.required_action_type
                            == RequiredActionType.CONFIRM_FIELDS.value,
                            work_items.c.closed_at.is_(None),
                        )
                    )
                    .mappings()
                    .one()
                )

                updated_checker_item = connection.execute(
                    update(job_items)
                    .where(
                        job_items.c.id == checker_item["id"],
                        job_items.c.task_state == TaskState.REQUIRES_USER_ACTION.value,
                        job_items.c.job_version == job_version,
                        job_items.c.action_token == action_token,
                    )
                    .values(
                        task_state=TaskState.SUCCEEDED.value,
                        blocked_action_type=None,
                        action_token=None,
                        action_expires_at=None,
                        resume_target=None,
                        lease_owner=None,
                        lease_expires_at=None,
                        heartbeat_at=None,
                        finished_at=now,
                        updated_at=now,
                    )
                )
                if updated_checker_item.rowcount != 1:
                    refreshed_job = _converge_job_row(
                        connection,
                        _load_job_row(connection, str(current_job["id"])),
                        now=now,
                    )
                    refreshed_message_version = _latest_message_version(
                        connection, str(refreshed_job["id"])
                    )
                    if TaskState(refreshed_job["task_state"]) is TaskState.SUCCEEDED:
                        reason_code = "action_token_consumed"
                        _insert_stale_action_audit_log(
                            connection,
                            company_id=company_id,
                            actor_id=actor_id,
                            actor_role="finance",
                            source_channel=SourceChannel(refreshed_job["source_channel"]),
                            job_id=str(refreshed_job["id"]),
                            reason_code=reason_code,
                            job_version=int(refreshed_job["job_version"]),
                            message_version=refreshed_message_version,
                        )
                        raise _build_required_action_conflict(
                            action_type=RequiredActionType.CONFIRM_FIELDS,
                            job_id=str(refreshed_job["id"]),
                            reason_code=reason_code,
                            job_version=int(refreshed_job["job_version"]),
                            message_version=refreshed_message_version,
                        )
                    else:
                        stale_reason_code = _guard_stale_reason_code(refreshed_job)
                        reason_code = stale_reason_code or "action_token_consumed"
                        _insert_stale_action_audit_log(
                            connection,
                            company_id=company_id,
                            actor_id=actor_id,
                            actor_role="finance",
                            source_channel=SourceChannel(refreshed_job["source_channel"]),
                            job_id=str(refreshed_job["id"]),
                            reason_code=reason_code,
                            job_version=int(refreshed_job["job_version"]),
                            message_version=refreshed_message_version,
                        )
                        raise _build_required_action_conflict(
                            action_type=RequiredActionType.CONFIRM_FIELDS,
                            job_id=str(refreshed_job["id"]),
                            reason_code=reason_code,
                            job_version=int(refreshed_job["job_version"]),
                            message_version=refreshed_message_version,
                        )
                else:
                    connection.execute(
                        update(work_items)
                        .where(work_items.c.id == work_item_row["id"])
                        .values(closed_at=now, updated_at=now)
                    )
                    connection.execute(
                        update(invoices)
                        .where(invoices.c.id == invoice_row["id"])
                        .values(
                            confirmation_status="confirmed",
                            updated_at=now,
                        )
                    )
                    upsert_ocr_invoice_record(
                        connection,
                        company_id=company_id,
                        invoice_id=str(invoice_row["id"]),
                        source_file_id=source_file_id,
                        job_id=str(current_job["id"]),
                        raw_values=None,
                        normalized_values=None,
                        confirmed_fields=persisted_confirmed_fields or confirmed_fields,
                        override_by=actor_id,
                        override_reason=override_reason,
                        override_at=now,
                        now=now,
                    )
                    project_confirmed_invoice_fields(
                        connection,
                        company_id=company_id,
                        source_file_id=source_file_id,
                        confirmed_fields=persisted_confirmed_fields or confirmed_fields,
                        now=now,
                    )
                    # 中文注释：人工确认同样只产出 confirmed evidence。
                    # 报销/外采入 PRD09 必须等待申请人提交审批并最终 approved；
                    # 此处禁止继续按 source_file 直接创建 reconciliation job。
                    _insert_action_token_consumed_audit_log(
                        connection,
                        company_id=company_id,
                        actor_id=actor_id,
                        actor_role="finance",
                        source_channel=SourceChannel(current_job["source_channel"]),
                        current_job=current_job,
                        checker_item=checker_item,
                        message_version=current_message_version,
                        action_type=RequiredActionType.CONFIRM_FIELDS.value,
                        resolution_payload=confirmed_fields,
                        now=now,
                    )
                    _insert_notification(
                        connection,
                        job_id=current_job["id"],
                        company_id=company_id,
                        recipient_id=actor_id,
                        channel=Channel(current_job["source_channel"]),
                        event_type=(
                            "completed_with_warning"
                            if current_job["verification_status"] == VerificationStatus.WARN.value
                            else "completed"
                        ),
                        task_state=TaskState.SUCCEEDED,
                        object_type="invoice",
                        object_id=invoice_row["id"],
                        summary="invoice OCR confirmation completed",
                        required_actor_role=None,
                        next_action=None,
                        deadline_at=None,
                        deeplink_url=_build_deeplink(current_job["id"]),
                    )
                    _insert_audit_log(
                        connection,
                        company_id=company_id,
                        actor_id=actor_id,
                        actor_role="finance",
                        action="ocr.confirm_fields",
                        object_type="invoice",
                        object_id=invoice_row["id"],
                        request_source=_request_source_for_source_channel(
                            SourceChannel(current_job["source_channel"])
                        ),
                        job_id=current_job["id"],
                        reason=json.dumps(
                            {
                                "override_reason": override_reason,
                                "override_by": actor_id,
                                "confirmed_fields": confirmed_fields,
                            },
                            ensure_ascii=True,
                            sort_keys=True,
                        ),
                        created_at=now,
                    )
                    connection.execute(
                        update(jobs)
                        .where(
                            jobs.c.id == current_job["id"],
                            jobs.c.job_version == job_version,
                        )
                        .values(
                            task_state=TaskState.SUCCEEDED.value,
                            required_actor_role=None,
                            required_actor_ref=None,
                            latest_message="invoice OCR confirmation completed",
                            finished_at=now,
                            current_job_item_id=item_map["publish_notification"]["id"],
                            updated_at=now,
                        )
                    )

                    resolution = _build_confirm_fields_resolution(
                        connection.execute(select(jobs).where(jobs.c.id == current_job["id"]))
                        .mappings()
                        .one()
                    )
    assert resolution is not None
    return resolution


def resolve_mark_invalid(
    *,
    company_id: str,
    source_file_id: str,
    job_id: str,
    job_version: int,
    action_token: str,
    actor_id: str,
    invalid_reason: str | None,
) -> ConfirmFieldsResolution:
    engine = get_engine()
    now = _utc_now()
    resolution: ConfirmFieldsResolution | None = None
    with engine.connect() as connection:
        with connection.begin():
            job_row = (
                connection.execute(
                    select(jobs).where(
                        jobs.c.company_id == company_id,
                        jobs.c.id == job_id,
                        jobs.c.job_type == OCR_JOB_TYPE,
                        jobs.c.business_ref_id == source_file_id,
                    )
                )
                .mappings()
                .one_or_none()
            )
            if job_row is None:
                raise RequiredActionNotFoundError(
                    f"mark_invalid action not found for source_file_id={source_file_id}"
                )

            current_job = _converge_job_row(connection, job_row, now=now)
            item_map = _load_job_item_map(connection, str(current_job["id"]))
            checker_item = item_map["run_checker"]
            current_message_version = _latest_message_version(connection, str(current_job["id"]))

            if TaskState(current_job["task_state"]) is TaskState.SUCCEEDED:
                _insert_stale_action_audit_log(
                    connection,
                    company_id=company_id,
                    actor_id=actor_id,
                    actor_role="finance",
                    source_channel=SourceChannel(current_job["source_channel"]),
                    job_id=str(current_job["id"]),
                    reason_code="action_token_consumed",
                    job_version=int(current_job["job_version"]),
                    message_version=current_message_version,
                )
                raise _build_required_action_conflict(
                    action_type=RequiredActionType.MARK_INVALID,
                    job_id=str(current_job["id"]),
                    reason_code="action_token_consumed",
                    job_version=int(current_job["job_version"]),
                    message_version=current_message_version,
                )
            else:
                stale_reason_code = _guard_stale_reason_code(current_job)
                if stale_reason_code is not None:
                    _insert_stale_action_audit_log(
                        connection,
                        company_id=company_id,
                        actor_id=actor_id,
                        actor_role="finance",
                        source_channel=SourceChannel(current_job["source_channel"]),
                        job_id=str(current_job["id"]),
                        reason_code=stale_reason_code,
                        job_version=int(current_job["job_version"]),
                        message_version=current_message_version,
                    )
                    raise _build_required_action_conflict(
                        action_type=RequiredActionType.MARK_INVALID,
                        job_id=str(current_job["id"]),
                        reason_code=stale_reason_code,
                        job_version=int(current_job["job_version"]),
                        message_version=current_message_version,
                    )

                if int(current_job["job_version"]) != job_version:
                    _insert_stale_action_audit_log(
                        connection,
                        company_id=company_id,
                        actor_id=actor_id,
                        actor_role="finance",
                        source_channel=SourceChannel(current_job["source_channel"]),
                        job_id=str(current_job["id"]),
                        reason_code="job_version_mismatch",
                        job_version=int(current_job["job_version"]),
                        message_version=current_message_version,
                    )
                    raise _build_required_action_conflict(
                        action_type=RequiredActionType.MARK_INVALID,
                        job_id=str(current_job["id"]),
                        reason_code="job_version_mismatch",
                        job_version=int(current_job["job_version"]),
                        message_version=current_message_version,
                    )

                if not _is_ocr_checksum_canonical_owner(
                    connection,
                    company_id=company_id,
                    source_file_id=source_file_id,
                    job_id=str(current_job["id"]),
                ):
                    raise _build_required_action_conflict(
                        action_type=RequiredActionType.MARK_INVALID,
                        job_id=str(current_job["id"]),
                        reason_code="ocr_checksum_canonical_conflict",
                        job_version=int(current_job["job_version"]),
                        message_version=current_message_version,
                    )

                invoice_row = (
                    connection.execute(
                        select(invoices).where(
                            invoices.c.company_id == company_id,
                            invoices.c.source_file_id == source_file_id,
                        )
                    )
                    .mappings()
                    .one()
                )
                work_item_row = (
                    connection.execute(
                        select(work_items).where(
                            work_items.c.job_id == current_job["id"],
                            work_items.c.required_action_type
                            == RequiredActionType.MARK_INVALID.value,
                            work_items.c.closed_at.is_(None),
                        )
                    )
                    .mappings()
                    .one()
                )

                updated_checker_item = connection.execute(
                    update(job_items)
                    .where(
                        job_items.c.id == checker_item["id"],
                        job_items.c.task_state == TaskState.REQUIRES_USER_ACTION.value,
                        job_items.c.job_version == job_version,
                        job_items.c.action_token == action_token,
                    )
                    .values(
                        task_state=TaskState.SUCCEEDED.value,
                        blocked_action_type=None,
                        action_token=None,
                        action_expires_at=None,
                        resume_target=None,
                        lease_owner=None,
                        lease_expires_at=None,
                        heartbeat_at=None,
                        finished_at=now,
                        updated_at=now,
                    )
                )
                if updated_checker_item.rowcount != 1:
                    refreshed_job = _converge_job_row(
                        connection,
                        _load_job_row(connection, str(current_job["id"])),
                        now=now,
                    )
                    refreshed_message_version = _latest_message_version(
                        connection, str(refreshed_job["id"])
                    )
                    if TaskState(refreshed_job["task_state"]) is TaskState.SUCCEEDED:
                        reason_code = "action_token_consumed"
                        _insert_stale_action_audit_log(
                            connection,
                            company_id=company_id,
                            actor_id=actor_id,
                            actor_role="finance",
                            source_channel=SourceChannel(refreshed_job["source_channel"]),
                            job_id=str(refreshed_job["id"]),
                            reason_code=reason_code,
                            job_version=int(refreshed_job["job_version"]),
                            message_version=refreshed_message_version,
                        )
                        raise _build_required_action_conflict(
                            action_type=RequiredActionType.MARK_INVALID,
                            job_id=str(refreshed_job["id"]),
                            reason_code=reason_code,
                            job_version=int(refreshed_job["job_version"]),
                            message_version=refreshed_message_version,
                        )
                    else:
                        stale_reason_code = _guard_stale_reason_code(refreshed_job)
                        reason_code = stale_reason_code or "action_token_consumed"
                        _insert_stale_action_audit_log(
                            connection,
                            company_id=company_id,
                            actor_id=actor_id,
                            actor_role="finance",
                            source_channel=SourceChannel(refreshed_job["source_channel"]),
                            job_id=str(refreshed_job["id"]),
                            reason_code=reason_code,
                            job_version=int(refreshed_job["job_version"]),
                            message_version=refreshed_message_version,
                        )
                        raise _build_required_action_conflict(
                            action_type=RequiredActionType.MARK_INVALID,
                            job_id=str(refreshed_job["id"]),
                            reason_code=reason_code,
                            job_version=int(refreshed_job["job_version"]),
                            message_version=refreshed_message_version,
                        )
                else:
                    invalid_summary = (
                        "invoice OCR completed: file marked invalid and cannot be used downstream"
                    )
                    # `mark_invalid` 是“人工收口成功”，不是“解析执行失败”。
                    # 因此这里要把 job 收口到 `succeeded + FAIL`，同时把正式结果标记为
                    # `rejected`，既保留审计留痕，也避免 `_has_persisted_final_result`
                    # 把它误判成可下游消费的 confirmed 结果。
                    connection.execute(
                        update(work_items)
                        .where(work_items.c.id == work_item_row["id"])
                        .values(
                            business_state=BusinessState.REJECTED.value,
                            closed_at=now,
                            updated_at=now,
                        )
                    )
                    connection.execute(
                        update(invoices)
                        .where(invoices.c.id == invoice_row["id"])
                        .values(
                            verification_status=VerificationStatus.FAIL.value,
                            confirmation_status="rejected",
                            updated_at=now,
                        )
                    )
                    upsert_ocr_invoice_record(
                        connection,
                        company_id=company_id,
                        invoice_id=str(invoice_row["id"]),
                        source_file_id=source_file_id,
                        job_id=str(current_job["id"]),
                        raw_values=None,
                        normalized_values=None,
                        confirmed_fields=None,
                        override_by=actor_id,
                        override_reason=invalid_reason,
                        override_at=now,
                        now=now,
                    )
                    connection.execute(
                        update(ocr_invoice_records)
                        # `upsert_ocr_invoice_record()` 以 `company_id + source_file_id`
                        # 作为唯一定位键，这里必须按同一组租户作用域回写记录，
                        # 不能只靠 `source_file_id`，否则会误清其他租户的正式 OCR 结果。
                        .where(
                            ocr_invoice_records.c.company_id == company_id,
                            ocr_invoice_records.c.source_file_id == source_file_id,
                        )
                        .values(confirmed_fields_json=null())
                    )
                    _insert_action_token_consumed_audit_log(
                        connection,
                        company_id=company_id,
                        actor_id=actor_id,
                        actor_role="finance",
                        source_channel=SourceChannel(current_job["source_channel"]),
                        current_job=current_job,
                        checker_item=checker_item,
                        message_version=current_message_version,
                        action_type=RequiredActionType.MARK_INVALID.value,
                        resolution_payload={"invalid_reason": invalid_reason},
                        now=now,
                    )
                    _insert_notification(
                        connection,
                        job_id=current_job["id"],
                        company_id=company_id,
                        recipient_id=actor_id,
                        channel=Channel(current_job["source_channel"]),
                        event_type="completed",
                        task_state=TaskState.SUCCEEDED,
                        object_type="invoice",
                        object_id=invoice_row["id"],
                        summary=invalid_summary,
                        required_actor_role=None,
                        next_action=None,
                        deadline_at=None,
                        deeplink_url=_build_deeplink(current_job["id"]),
                    )
                    _insert_audit_log(
                        connection,
                        company_id=company_id,
                        actor_id=actor_id,
                        actor_role="finance",
                        action="ocr.mark_invalid",
                        object_type="invoice",
                        object_id=invoice_row["id"],
                        request_source=_request_source_for_source_channel(
                            SourceChannel(current_job["source_channel"])
                        ),
                        job_id=current_job["id"],
                        reason=json.dumps(
                            {
                                "invalid_reason": invalid_reason,
                                "override_by": actor_id,
                            },
                            ensure_ascii=True,
                            sort_keys=True,
                        ),
                        created_at=now,
                    )
                    connection.execute(
                        update(jobs)
                        .where(
                            jobs.c.id == current_job["id"],
                            jobs.c.job_version == job_version,
                        )
                        .values(
                            task_state=TaskState.SUCCEEDED.value,
                            verification_status=VerificationStatus.FAIL.value,
                            required_actor_role=None,
                            required_actor_ref=None,
                            deadline_at=None,
                            latest_message=invalid_summary,
                            finished_at=now,
                            current_job_item_id=item_map["publish_notification"]["id"],
                            updated_at=now,
                        )
                    )

                    resolution = _build_confirm_fields_resolution(
                        connection.execute(select(jobs).where(jobs.c.id == current_job["id"]))
                        .mappings()
                        .one()
                    )
    assert resolution is not None
    return resolution


def _guard_stale_reason_code(job_row: RowMapping | dict[str, Any]) -> str | None:
    task_state = TaskState(job_row["task_state"])
    if task_state is TaskState.EXPIRED:
        if job_row["expired_reason"] == EXPIRED_REASON_SUPERSEDED_BY_NEWER_VERSION:
            return "superseded"
        return "expired"
    if task_state is TaskState.CANCELLED:
        return "expired"
    return None


def _build_required_action_conflict(
    *,
    action_type: RequiredActionType,
    job_id: str,
    reason_code: str,
    job_version: int | None,
    message_version: int | None,
) -> RequiredActionConflictError:
    message = {
        "superseded": "task has been updated; use the latest version",
        "expired": "action has expired",
        "job_version_mismatch": "task version is stale",
        "message_version_mismatch": "message version is stale",
        "action_token_mismatch": "action token is invalid",
        "action_token_consumed": "action token has already been consumed",
        "actor_mismatch": "action is assigned to a different actor",
        "object_version_mismatch": "action object version is stale",
        "job_item_mismatch": "task item is not current",
        "action_type_mismatch": "action type does not match current task",
        "resume_target_mismatch": "resume target does not match employee decision",
        "employee_decision_mismatch": "employee decision is not supported",
        "source_channel_mismatch": "employee Teams action requires a Teams-origin task",
        "source_file_mismatch": "source_file does not match the current task",
        "payload_mismatch": "employee action replay payload does not match original resolution",
    }.get(reason_code, "required action cannot be applied")
    error_cls: type[RequiredActionConflictError]
    if action_type is RequiredActionType.CONFIRM_FIELDS:
        error_cls = ConfirmFieldsActionConflictError
    else:
        error_cls = RequiredActionConflictError
    return error_cls(
        message,
        job_id=job_id,
        reason_code=reason_code,
        job_version=job_version,
        message_version=message_version,
    )


def _insert_action_token_consumed_audit_log(
    connection: Connection,
    *,
    company_id: str,
    actor_id: str,
    actor_role: str,
    source_channel: SourceChannel,
    current_job: RowMapping | dict[str, Any],
    checker_item: RowMapping | dict[str, Any],
    message_version: int | None,
    action_type: str,
    resolution_payload: Mapping[str, object] | None,
    now: datetime,
) -> None:
    """记录 formal action 成功消费 action token 的安全审计行。

    中文说明：
    raw action_token 只允许短暂存在于当前事务内用于 CAS 更新，业务结果落库后必须
    清空 job_item 上的凭证字段。审计行只保存安全摘要和版本定位字段，供 replay /
    incident 排查使用，不能写入用户提交的财务字段原文。
    """

    action_token = str(checker_item["action_token"]) if checker_item["action_token"] else None
    expires_at = _as_utc_datetime(checker_item["action_expires_at"])
    _insert_audit_log(
        connection,
        company_id=company_id,
        actor_id=actor_id,
        actor_role=actor_role,
        action="task.action_token.consumed",
        object_type="job_item",
        object_id=str(checker_item["id"]),
        request_source=_request_source_for_source_channel(source_channel),
        job_id=str(current_job["id"]),
        reason=build_action_token_lifecycle_audit_reason(
            company_id=company_id,
            job_id=str(current_job["id"]),
            job_item_id=str(checker_item["id"]),
            job_version=int(current_job["job_version"]),
            message_version=message_version,
            object_version=str(current_job["business_ref_id"]),
            action_type=action_type,
            action_token=action_token,
            actor_id=actor_id,
            actor_role=actor_role,
            resume_target=(
                str(checker_item["resume_target"]) if checker_item["resume_target"] else None
            ),
            reason_code="action_token_consumed",
            job_type=OCR_JOB_TYPE,
            occurred_at=now,
            expires_at=expires_at,
            resolution_payload=resolution_payload,
        ),
        created_at=now,
    )


def _insert_stale_action_audit_log(
    connection: Connection,
    *,
    company_id: str,
    actor_id: str,
    actor_role: str | None,
    source_channel: SourceChannel,
    job_id: str,
    reason_code: str,
    job_version: int | None,
    message_version: int | None,
) -> None:
    occurred_at = _utc_now()
    job_row = (
        connection.execute(
            select(jobs.c.job_type, jobs.c.business_ref_id).where(jobs.c.id == job_id)
        )
        .mappings()
        .one_or_none()
    )
    checker_item = (
        connection.execute(
            select(job_items).where(
                job_items.c.job_id == job_id,
                job_items.c.item_key == "run_checker",
            )
        )
        .mappings()
        .one_or_none()
    )
    reason = build_action_token_lifecycle_audit_reason(
        company_id=company_id,
        job_id=job_id,
        job_item_id=str(checker_item["id"]) if checker_item is not None else None,
        job_version=job_version,
        message_version=message_version,
        object_version=str(job_row["business_ref_id"]) if job_row is not None else None,
        action_type=(
            str(checker_item["blocked_action_type"])
            if checker_item is not None and checker_item["blocked_action_type"]
            else None
        ),
        action_token=(
            str(checker_item["action_token"])
            if checker_item is not None and checker_item["action_token"]
            else None
        ),
        actor_id=actor_id,
        actor_role=actor_role,
        resume_target=(
            str(checker_item["resume_target"])
            if checker_item is not None and checker_item["resume_target"]
            else None
        ),
        reason_code=reason_code,
        job_type=str(job_row["job_type"]) if job_row is not None else OCR_JOB_TYPE,
        occurred_at=occurred_at,
        expires_at=(
            _as_utc_datetime(checker_item["action_expires_at"])
            if checker_item is not None
            else None
        ),
        resolution_payload=None,
    )
    # 中文说明：
    # guard 分支会通过异常返回 410，外层只读事务会随异常回滚。拒绝审计必须独立
    # 提交，否则 wrong-token / stale-version 的生命周期 reason 会在失败路径丢失。
    with get_engine().begin() as audit_connection:
        _insert_audit_log(
            audit_connection,
            company_id=company_id,
            actor_id=actor_id,
            actor_role=actor_role,
            action="task.action_token.rejected",
            object_type="job_item" if checker_item is not None else "job",
            object_id=str(checker_item["id"]) if checker_item is not None else job_id,
            request_source=_request_source_for_source_channel(source_channel),
            job_id=job_id,
            reason=reason,
            created_at=occurred_at,
        )
