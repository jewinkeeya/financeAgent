from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.task_action_token_validator import safe_action_token_id
from keeya_api.infra.database import get_engine
from keeya_domain import (
    Channel,
    RequestSource,
    RequiredActionType,
    SourceChannel,
    TaskState,
    VerificationStatus,
)
from migrations.schema import (  # type: ignore[import-untyped]
    invoices,
    job_items,
    jobs,
    notifications,
    source_files,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    ACTION_DEADLINE_HOURS,
    EMPLOYEE_RESOLUTION_AUDIT_ACTION,
    EMPLOYEE_RESOLUTION_SCHEMA,
    EXPIRED_REASON_SUPERSEDED_BY_NEWER_VERSION,
    OCR_JOB_TYPE,
    OcrTaskSummary,
    RequiredActionConflictError,
    RequiredActionNotFoundError,
    SourceFileNotFoundError,
)
from .recovery import (
    _close_open_work_items,
    _converge_job_row,
    _expire_job,
    _load_invoice_row_for_job,
    _load_job_row,
)
from .required_actions import (
    _build_required_action_conflict,
    _guard_stale_reason_code,
    _insert_stale_action_audit_log,
)
from .storage import (
    _create_or_replace_work_item,
    _insert_audit_log,
    _insert_notification,
    _latest_message_version,
    _load_employee_action_resolution_journal,
    _upsert_invoice,
)
from .submission_core import (
    _create_or_reuse_ocr_submission_in_connection,
)
from .summary import (
    _build_ocr_task_summary,
)
from .value_helpers import (
    _as_utc_datetime,
    _build_deeplink,
    _build_ocr_action_object_version,
    _coerce_optional_int,
    _isoformat,
    _utc_now,
)


def resolve_employee_team_action(
    *,
    company_id: str,
    source_file_id: str,
    job_id: str,
    job_item_id: str,
    job_version: int,
    message_version: int,
    object_version: str,
    action_type: RequiredActionType,
    action_token: str,
    action_expires_at: str,
    actor_id: str,
    actor_user_id: str | None,
    employee_decision: str,
    feedback_note: str | None,
    replacement_source_file_id: str | None,
    resume_target: str,
) -> OcrTaskSummary:
    engine = get_engine()
    now = _utc_now()
    normalized_payload = _normalize_employee_action_payload(
        company_id=company_id,
        source_file_id=source_file_id,
        job_id=job_id,
        job_item_id=job_item_id,
        job_version=job_version,
        message_version=message_version,
        object_version=object_version,
        action_type=action_type,
        actor_id=actor_id,
        employee_decision=employee_decision,
        feedback_note=feedback_note,
        replacement_source_file_id=replacement_source_file_id,
        resume_target=resume_target,
    )
    payload_hash = _hash_employee_action_payload(normalized_payload)
    with engine.connect() as connection:
        with connection.begin():
            job_row = connection.execute(
                select(jobs).where(
                    jobs.c.company_id == company_id,
                    jobs.c.id == job_id,
                    jobs.c.job_type == OCR_JOB_TYPE,
                    jobs.c.business_ref_id == source_file_id,
                )
            ).mappings().one_or_none()
            if job_row is None:
                raise RequiredActionNotFoundError(
                    f"employee OCR action not found for source_file_id={source_file_id}"
                )

            replay_summary = _load_employee_action_replay_summary(
                connection,
                company_id=company_id,
                job_id=job_id,
                action_type=action_type,
                action_token=action_token,
                actor_id=actor_id,
                normalized_payload_hash=payload_hash,
                now=now,
            )
            if replay_summary is not None:
                return replay_summary

            current_job = _converge_job_row(connection, job_row, now=now)
            current_message_version = _latest_message_version(connection, job_id)
            current_item = _load_current_action_item(
                connection,
                job_row=current_job,
                requested_job_item_id=job_item_id,
            )

            _validate_employee_team_action_round(
                connection,
                company_id=company_id,
                source_file_id=source_file_id,
                actor_id=actor_id,
                action_type=action_type,
                action_token=action_token,
                action_expires_at=action_expires_at,
                job_item_id=job_item_id,
                job_version=job_version,
                message_version=message_version,
                object_version=object_version,
                employee_decision=employee_decision,
                replacement_source_file_id=replacement_source_file_id,
                resume_target=resume_target,
                current_job=current_job,
                current_item=current_item,
                current_message_version=current_message_version,
                now=now,
            )
            assert current_item is not None

            if replacement_source_file_id is not None:
                return _resolve_employee_replacement_action(
                    connection,
                    current_job=current_job,
                    current_item=current_item,
                    company_id=company_id,
                    source_file_id=source_file_id,
                    replacement_source_file_id=replacement_source_file_id,
                    actor_id=actor_id,
                    actor_user_id=actor_user_id,
                    action_type=action_type,
                    action_token=action_token,
                    job_version=job_version,
                    message_version=message_version,
                    object_version=object_version,
                    resume_target=resume_target,
                    employee_decision=employee_decision,
                    feedback_note=feedback_note,
                    normalized_payload=normalized_payload,
                    normalized_payload_hash=payload_hash,
                    now=now,
                )

            return _resolve_employee_finance_handoff_action(
                connection,
                current_job=current_job,
                current_item=current_item,
                company_id=company_id,
                source_file_id=source_file_id,
                actor_id=actor_id,
                action_type=action_type,
                action_token=action_token,
                job_version=job_version,
                message_version=message_version,
                object_version=object_version,
                resume_target=resume_target,
                employee_decision=employee_decision,
                feedback_note=feedback_note,
                normalized_payload=normalized_payload,
                normalized_payload_hash=payload_hash,
                now=now,
            )

def _normalize_employee_action_payload(
    *,
    company_id: str,
    source_file_id: str,
    job_id: str,
    job_item_id: str,
    job_version: int,
    message_version: int,
    object_version: str,
    action_type: RequiredActionType,
    actor_id: str,
    employee_decision: str,
    feedback_note: str | None,
    replacement_source_file_id: str | None,
    resume_target: str,
) -> dict[str, object]:
    return {
        "schema": EMPLOYEE_RESOLUTION_SCHEMA,
        "company_id": company_id,
        "source_file_id": source_file_id,
        "job_id": job_id,
        "job_item_id": job_item_id,
        "job_version": job_version,
        "message_version": message_version,
        "object_version": object_version,
        "action_type": action_type.value,
        "actor_id": actor_id,
        "actor_role": "employee",
        "auth_channel": Channel.TEAM_BOT.value,
        "decision": employee_decision,
        "feedback_note": feedback_note.strip() if feedback_note else None,
        "replacement_source_file_id": replacement_source_file_id,
        "resume_target": resume_target,
    }


def _hash_employee_action_payload(payload: dict[str, object]) -> str:
    canonical = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _load_employee_action_replay_summary(
    connection: Connection,
    *,
    company_id: str,
    job_id: str,
    action_type: RequiredActionType,
    action_token: str,
    actor_id: str,
    normalized_payload_hash: str,
    now: datetime,
) -> OcrTaskSummary | None:
    journal = _load_employee_action_resolution_journal(
        connection,
        company_id=company_id,
        job_id=job_id,
        action_token=safe_action_token_id(action_token),
    )
    if journal is None:
        return None
    if (
        journal.get("actor_id") != actor_id
        or journal.get("company_id") != company_id
        or journal.get("normalized_payload_hash") != normalized_payload_hash
    ):
        # 中文说明：token 已在 resolution journal 中成功消费，payload 不一致时
        # 也不能回到当前任务轮次继续处理；只返回结构化生命周期拒绝。
        raise RequiredActionConflictError(
            "employee OCR action replay payload does not match original resolution",
            job_id=job_id,
            reason_code="payload_mismatch",
            job_version=_coerce_optional_int(journal.get("job_version")),
            message_version=_coerce_optional_int(journal.get("message_version")),
        )
    # employee action token 被成功消费后，后续重放必须先走 journal。
    # 即使旧卡后来因 handoff、supersede 或自然过期变成 stale，也不能再按当前
    # action round 重新校验并产生第二次 notification / audit。merge-plan 取消
    # 202 latest-state replay，所以这里直接抛 410-compatible 生命周期错误。
    replay_job_row = _converge_job_row(connection, _load_job_row(connection, job_id), now=now)
    raise _build_required_action_conflict(
        action_type=action_type,
        job_id=job_id,
        reason_code="action_token_consumed",
        job_version=_coerce_optional_int(replay_job_row.get("job_version")),
        message_version=_coerce_optional_int(journal.get("message_version")),
    )


def _load_current_action_item(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    requested_job_item_id: str,
) -> dict[str, Any] | None:
    current_job_item_id = job_row.get("current_job_item_id")
    if current_job_item_id is None or str(current_job_item_id) != requested_job_item_id:
        return None
    row = connection.execute(
        select(job_items).where(job_items.c.id == requested_job_item_id)
    ).mappings().one_or_none()
    return dict(row) if row is not None else None


def _validate_employee_team_action_round(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    actor_id: str,
    action_type: RequiredActionType,
    action_token: str,
    action_expires_at: str,
    job_item_id: str,
    job_version: int,
    message_version: int,
    object_version: str,
    employee_decision: str,
    replacement_source_file_id: str | None,
    resume_target: str,
    current_job: RowMapping | dict[str, Any],
    current_item: dict[str, Any] | None,
    current_message_version: int,
    now: datetime,
) -> None:
    def reject(reason_code: str) -> None:
        _raise_employee_action_conflict(
            connection,
            company_id=company_id,
            actor_id=actor_id,
            action_type=action_type,
            current_job=current_job,
            reason_code=reason_code,
            job_version=int(current_job["job_version"]),
            message_version=current_message_version,
        )

    stale_reason_code = _guard_stale_reason_code(current_job)
    if stale_reason_code is not None:
        reject(stale_reason_code)
    if current_item is None:
        reject("job_item_mismatch")
    assert current_item is not None
    if SourceChannel(current_job["source_channel"]) is not SourceChannel.TEAM_BOT:
        reject("source_channel_mismatch")
    if TaskState(current_job["task_state"]) is not TaskState.REQUIRES_USER_ACTION:
        reject("action_token_consumed")
    if str(current_job["business_ref_id"]) != source_file_id:
        reject("source_file_mismatch")
    if int(current_job["job_version"]) != job_version:
        reject("job_version_mismatch")
    if current_message_version != message_version:
        reject("message_version_mismatch")
    if str(current_item["id"]) != job_item_id:
        reject("job_item_mismatch")

    expected_object_version = _build_ocr_action_object_version(
        job_id=str(current_job["id"]),
        job_item_id=str(current_item["id"]),
        job_version=int(current_job["job_version"]),
        message_version=current_message_version,
    )
    if object_version != expected_object_version:
        reject("object_version_mismatch")

    current_action_expires_at = _as_utc_datetime(current_item["action_expires_at"])
    client_action_expires_at = _as_utc_datetime(action_expires_at)
    if current_action_expires_at is None or client_action_expires_at is None:
        reject("action_token_mismatch")
    assert current_action_expires_at is not None
    assert client_action_expires_at is not None
    if current_action_expires_at <= now or client_action_expires_at <= now:
        reject("expired")
    if _isoformat(current_action_expires_at) != _isoformat(client_action_expires_at):
        reject("action_token_mismatch")
    if str(current_item["action_token"]) != action_token:
        reject("action_token_mismatch")
    if current_item["blocked_action_type"] != action_type.value:
        reject("action_type_mismatch")
    if action_type not in {
        RequiredActionType.CONFIRM_FIELDS,
        RequiredActionType.UPLOAD_MISSING_FILE,
    }:
        reject("action_type_mismatch")
    if (
        current_job["required_actor_role"] != "employee"
        or current_job["required_actor_ref"] != actor_id
    ):
        reject("actor_mismatch")
    if employee_decision == "correct":
        if action_type is not RequiredActionType.CONFIRM_FIELDS:
            reject("action_type_mismatch")
        if replacement_source_file_id is not None or resume_target != "finance_confirm_fields":
            reject("resume_target_mismatch")
    elif employee_decision == "incorrect":
        expected_resume_target = (
            "replacement_ocr_job"
            if replacement_source_file_id is not None
            else "finance_confirm_fields"
        )
        if resume_target != expected_resume_target:
            reject("resume_target_mismatch")
    else:
        reject("employee_decision_mismatch")


def _raise_employee_action_conflict(
    connection: Connection,
    *,
    company_id: str,
    actor_id: str,
    action_type: RequiredActionType,
    current_job: RowMapping | dict[str, Any],
    reason_code: str,
    job_version: int | None,
    message_version: int | None,
) -> None:
    _insert_stale_action_audit_log(
        connection,
        company_id=company_id,
        actor_id=actor_id,
        actor_role="employee",
        source_channel=SourceChannel(current_job["source_channel"]),
        job_id=str(current_job["id"]),
        reason_code=reason_code,
        job_version=job_version,
        message_version=message_version,
    )
    raise _build_required_action_conflict(
        action_type=action_type,
        job_id=str(current_job["id"]),
        reason_code=reason_code,
        job_version=job_version,
        message_version=message_version,
    )


def _latest_message_version_matches(job_id: str, message_version: int) -> Any:
    latest_message_version = (
        select(func.max(notifications.c.message_version))
        .where(notifications.c.job_id == job_id)
        .scalar_subquery()
    )
    return latest_message_version == message_version


def _employee_action_round_is_current(
    *,
    current_job: RowMapping | dict[str, Any],
    current_item: dict[str, Any],
    company_id: str,
    source_file_id: str,
    actor_id: str,
    job_version: int,
    message_version: int,
) -> Any:
    # 员工 Teams 卡片的“可消费 action round”不只由
    # job_item token 决定，还必须同时绑定 job 当前指针、任务状态、负责人和
    # 最新消息版本。这样即使校验后马上发布了新卡片，旧卡片 CAS 也会失败。
    return (
        select(jobs.c.id)
        .where(
            jobs.c.id == current_job["id"],
            jobs.c.company_id == company_id,
            jobs.c.job_type == OCR_JOB_TYPE,
            jobs.c.business_ref_id == source_file_id,
            jobs.c.current_job_item_id == current_item["id"],
            jobs.c.task_state == TaskState.REQUIRES_USER_ACTION.value,
            jobs.c.job_version == job_version,
            jobs.c.required_actor_role == "employee",
            jobs.c.required_actor_ref == actor_id,
            _latest_message_version_matches(str(current_job["id"]), message_version),
        )
        .exists()
    )


def _resolve_employee_action_cas_miss(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    actor_id: str,
    action_type: RequiredActionType,
    action_token: str,
    job_version: int,
    message_version: int,
    current_job: RowMapping | dict[str, Any],
    current_item: dict[str, Any],
    normalized_payload_hash: str,
    now: datetime,
) -> OcrTaskSummary:
    replay = _load_employee_action_replay_summary(
        connection,
        company_id=company_id,
        job_id=str(current_job["id"]),
        action_type=action_type,
        action_token=action_token,
        actor_id=actor_id,
        normalized_payload_hash=normalized_payload_hash,
        now=now,
    )
    if replay is not None:
        return replay
    reason_code, current_job_version, current_message_version = _employee_action_cas_miss_reason(
        connection,
        company_id=company_id,
        source_file_id=source_file_id,
        actor_id=actor_id,
        action_type=action_type,
        action_token=action_token,
        job_version=job_version,
        message_version=message_version,
        current_job=current_job,
        current_item=current_item,
        now=now,
    )
    _raise_employee_action_conflict(
        connection,
        company_id=company_id,
        actor_id=actor_id,
        action_type=action_type,
        current_job=current_job,
        reason_code=reason_code,
        job_version=current_job_version,
        message_version=current_message_version,
    )
    raise AssertionError("unreachable employee action CAS conflict")


def _employee_action_cas_miss_reason(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    actor_id: str,
    action_type: RequiredActionType,
    action_token: str,
    job_version: int,
    message_version: int,
    current_job: RowMapping | dict[str, Any],
    current_item: dict[str, Any],
    now: datetime,
) -> tuple[str, int | None, int | None]:
    refreshed_job = _converge_job_row(
        connection,
        _load_job_row(connection, str(current_job["id"])),
        now=now,
    )
    current_job_version = int(refreshed_job["job_version"])
    current_message_version = _latest_message_version(connection, str(refreshed_job["id"]))
    stale_reason_code = _guard_stale_reason_code(refreshed_job)
    if stale_reason_code is not None:
        return stale_reason_code, current_job_version, current_message_version
    if current_message_version != message_version:
        return "message_version_mismatch", current_job_version, current_message_version
    if str(refreshed_job["business_ref_id"]) != source_file_id:
        return "source_file_mismatch", current_job_version, current_message_version
    if int(refreshed_job["job_version"]) != job_version:
        return "job_version_mismatch", current_job_version, current_message_version
    if TaskState(refreshed_job["task_state"]) is not TaskState.REQUIRES_USER_ACTION:
        return "action_token_consumed", current_job_version, current_message_version
    if (
        str(refreshed_job["current_job_item_id"]) != str(current_item["id"])
        or refreshed_job["company_id"] != company_id
    ):
        return "job_item_mismatch", current_job_version, current_message_version
    if (
        refreshed_job["required_actor_role"] != "employee"
        or refreshed_job["required_actor_ref"] != actor_id
    ):
        return "actor_mismatch", current_job_version, current_message_version

    refreshed_item = connection.execute(
        select(job_items).where(job_items.c.id == current_item["id"])
    ).mappings().one_or_none()
    if refreshed_item is None:
        return "job_item_mismatch", current_job_version, current_message_version
    if refreshed_item["blocked_action_type"] != action_type.value:
        return "action_type_mismatch", current_job_version, current_message_version
    if refreshed_item["action_token"] != action_token:
        return "action_token_mismatch", current_job_version, current_message_version
    return "action_token_consumed", current_job_version, current_message_version


def _resolve_employee_finance_handoff_action(
    connection: Connection,
    *,
    current_job: RowMapping | dict[str, Any],
    current_item: dict[str, Any],
    company_id: str,
    source_file_id: str,
    actor_id: str,
    action_type: RequiredActionType,
    action_token: str,
    job_version: int,
    message_version: int,
    object_version: str,
    resume_target: str,
    employee_decision: str,
    feedback_note: str | None,
    normalized_payload: dict[str, object],
    normalized_payload_hash: str,
    now: datetime,
) -> OcrTaskSummary:
    deadline_at = now + timedelta(hours=ACTION_DEADLINE_HOURS)
    finance_action_token = str(uuid4())
    updated_action = connection.execute(
        update(job_items)
        .where(
            job_items.c.id == current_item["id"],
            job_items.c.job_id == current_job["id"],
            job_items.c.task_state == TaskState.REQUIRES_USER_ACTION.value,
            job_items.c.job_version == job_version,
            job_items.c.blocked_action_type == action_type.value,
            job_items.c.action_token == action_token,
            job_items.c.action_expires_at == current_item["action_expires_at"],
            _employee_action_round_is_current(
                current_job=current_job,
                current_item=current_item,
                company_id=company_id,
                source_file_id=source_file_id,
                actor_id=actor_id,
                job_version=job_version,
                message_version=message_version,
            ),
        )
        .values(
            blocked_action_type=RequiredActionType.CONFIRM_FIELDS.value,
            action_token=finance_action_token,
            action_expires_at=deadline_at,
            resume_target=resume_target,
            updated_at=now,
        )
    )
    if updated_action.rowcount != 1:
        return _resolve_employee_action_cas_miss(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
            actor_id=actor_id,
            action_type=action_type,
            action_token=action_token,
            job_version=job_version,
            message_version=message_version,
            current_job=current_job,
            current_item=current_item,
            normalized_payload_hash=normalized_payload_hash,
            now=now,
        )

    invoice_row = _load_invoice_row_for_job(connection, job_row=current_job)
    if invoice_row is None:
        invoice_id = _upsert_invoice(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
            verification_status=VerificationStatus(current_job["verification_status"]),
            confirmation_status="pending_review",
            now=now,
        )
    else:
        invoice_id = str(invoice_row["id"])
        connection.execute(
            update(invoices)
            .where(invoices.c.id == invoice_id)
            .values(confirmation_status="pending_review", updated_at=now)
        )

    handoff_summary = _employee_handoff_summary(
        decision=employee_decision,
        feedback_note=feedback_note,
    )
    _close_open_work_items(connection, job_id=str(current_job["id"]), now=now)
    _create_or_replace_work_item(
        connection,
        job_id=str(current_job["id"]),
        company_id=company_id,
        invoice_id=invoice_id,
        action_type=RequiredActionType.CONFIRM_FIELDS,
        summary=handoff_summary,
        required_actor_role="finance",
        required_actor_ref=None,
        deadline_at=deadline_at,
        now=now,
    )
    updated_job = connection.execute(
        update(jobs)
        .where(
            jobs.c.id == current_job["id"],
            jobs.c.company_id == company_id,
            jobs.c.job_type == OCR_JOB_TYPE,
            jobs.c.business_ref_id == source_file_id,
            jobs.c.current_job_item_id == current_item["id"],
            jobs.c.task_state == TaskState.REQUIRES_USER_ACTION.value,
            jobs.c.job_version == job_version,
            jobs.c.required_actor_role == "employee",
            jobs.c.required_actor_ref == actor_id,
            _latest_message_version_matches(str(current_job["id"]), message_version),
        )
        .values(
            task_state=TaskState.REQUIRES_USER_ACTION.value,
            required_actor_role="finance",
            required_actor_ref=None,
            deadline_at=deadline_at,
            latest_message=handoff_summary,
            updated_at=now,
        )
    )
    if updated_job.rowcount != 1:
        return _resolve_employee_action_cas_miss(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
            actor_id=actor_id,
            action_type=action_type,
            action_token=action_token,
            job_version=job_version,
            message_version=message_version,
            current_job=current_job,
            current_item=current_item,
            normalized_payload_hash=normalized_payload_hash,
            now=now,
        )
    _insert_notification(
        connection,
        job_id=str(current_job["id"]),
        company_id=company_id,
        recipient_id="finance",
        channel=Channel.DESKTOP,
        event_type="requires_user_action",
        task_state=TaskState.REQUIRES_USER_ACTION,
        object_type="invoice",
        object_id=invoice_id,
        summary=handoff_summary,
        required_actor_role="finance",
        next_action=RequiredActionType.CONFIRM_FIELDS.value,
        deadline_at=deadline_at,
        deeplink_url=_build_deeplink(str(current_job["id"])),
    )
    _insert_employee_action_resolution_audit(
        connection,
        company_id=company_id,
        actor_id=actor_id,
        job_id=str(current_job["id"]),
        job_item_id=str(current_item["id"]),
        object_version=object_version,
        action_type=action_type,
        action_token=action_token,
        source_file_id=source_file_id,
        employee_decision=employee_decision,
        feedback_note=feedback_note,
        replacement_source_file_id=None,
        outcome="finance_handoff",
        new_job_id=None,
        normalized_payload=normalized_payload,
        normalized_payload_hash=normalized_payload_hash,
        resume_target=resume_target,
        resolved_at=now,
    )
    refreshed_job = _converge_job_row(
        connection,
        _load_job_row(connection, str(current_job["id"])),
        now=now,
    )
    return _build_ocr_task_summary(connection, refreshed_job)


def _resolve_employee_replacement_action(
    connection: Connection,
    *,
    current_job: RowMapping | dict[str, Any],
    current_item: dict[str, Any],
    company_id: str,
    source_file_id: str,
    replacement_source_file_id: str,
    actor_id: str,
    actor_user_id: str | None,
    action_type: RequiredActionType,
    action_token: str,
    job_version: int,
    message_version: int,
    object_version: str,
    resume_target: str,
    employee_decision: str,
    feedback_note: str | None,
    normalized_payload: dict[str, object],
    normalized_payload_hash: str,
    now: datetime,
) -> OcrTaskSummary:
    _validate_replacement_source_file(
        connection,
        company_id=company_id,
        replacement_source_file_id=replacement_source_file_id,
        actor_user_id=actor_user_id or actor_id,
    )
    updated_action = connection.execute(
        update(job_items)
        .where(
            job_items.c.id == current_item["id"],
            job_items.c.job_id == current_job["id"],
            job_items.c.task_state == TaskState.REQUIRES_USER_ACTION.value,
            job_items.c.job_version == job_version,
            job_items.c.blocked_action_type == action_type.value,
            job_items.c.action_token == action_token,
            job_items.c.action_expires_at == current_item["action_expires_at"],
            _employee_action_round_is_current(
                current_job=current_job,
                current_item=current_item,
                company_id=company_id,
                source_file_id=source_file_id,
                actor_id=actor_id,
                job_version=job_version,
                message_version=message_version,
            ),
        )
        .values(
            task_state=TaskState.EXPIRED.value,
            blocked_action_type=None,
            action_token=None,
            action_expires_at=None,
            resume_target=resume_target,
            finished_at=now,
            updated_at=now,
        )
    )
    if updated_action.rowcount != 1:
        return _resolve_employee_action_cas_miss(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
            actor_id=actor_id,
            action_type=action_type,
            action_token=action_token,
            job_version=job_version,
            message_version=message_version,
            current_job=current_job,
            current_item=current_item,
            normalized_payload_hash=normalized_payload_hash,
            now=now,
        )

    replacement_job = _create_or_reuse_ocr_submission_in_connection(
        connection,
        company_id=company_id,
        source_file_id=replacement_source_file_id,
        source_channel=SourceChannel.TEAM_BOT,
        initiator_id=actor_id,
        source_file_owner_id=actor_user_id or actor_id,
        old_job_id=str(current_job["id"]),
        now=now,
    )
    updated_job = connection.execute(
        update(jobs)
        .where(
            jobs.c.id == current_job["id"],
            jobs.c.company_id == company_id,
            jobs.c.job_type == OCR_JOB_TYPE,
            jobs.c.business_ref_id == source_file_id,
            jobs.c.current_job_item_id == current_item["id"],
            jobs.c.task_state == TaskState.REQUIRES_USER_ACTION.value,
            jobs.c.job_version == job_version,
            jobs.c.required_actor_role == "employee",
            jobs.c.required_actor_ref == actor_id,
            _latest_message_version_matches(str(current_job["id"]), message_version),
        )
        .values(
            superseded_by_job_id=replacement_job.job_id,
            updated_at=now,
        )
    )
    if updated_job.rowcount != 1:
        return _resolve_employee_action_cas_miss(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
            actor_id=actor_id,
            action_type=action_type,
            action_token=action_token,
            job_version=job_version,
            message_version=message_version,
            current_job=current_job,
            current_item=current_item,
            normalized_payload_hash=normalized_payload_hash,
            now=now,
        )
    expired_job = _expire_job(
        connection,
        job_row={**dict(current_job), "superseded_by_job_id": replacement_job.job_id},
        now=now,
        reason=EXPIRED_REASON_SUPERSEDED_BY_NEWER_VERSION,
    )
    _insert_employee_action_resolution_audit(
        connection,
        company_id=company_id,
        actor_id=actor_id,
        job_id=str(current_job["id"]),
        job_item_id=str(current_item["id"]),
        object_version=object_version,
        action_type=action_type,
        action_token=action_token,
        source_file_id=source_file_id,
        employee_decision=employee_decision,
        feedback_note=feedback_note,
        replacement_source_file_id=replacement_source_file_id,
        outcome="replacement_submitted",
        new_job_id=replacement_job.job_id,
        normalized_payload=normalized_payload,
        normalized_payload_hash=normalized_payload_hash,
        resume_target=resume_target,
        resolved_at=now,
    )
    return _build_ocr_task_summary(connection, expired_job)


def _validate_replacement_source_file(
    connection: Connection,
    *,
    company_id: str,
    replacement_source_file_id: str,
    actor_user_id: str,
) -> None:
    # 员工 replacement 只允许引用同公司且由同一 Teams 员工上传的文件。
    # 这里保持原 store 的权限边界，防止通过替换动作跨员工或跨账套绑定凭证。
    source_file_row = connection.execute(
        select(source_files).where(
            source_files.c.company_id == company_id,
            source_files.c.id == replacement_source_file_id,
        )
    ).mappings().one_or_none()
    if source_file_row is None:
        raise SourceFileNotFoundError(
            "replacement source_file not found for "
            f"company_id={company_id} source_file_id={replacement_source_file_id}"
        )
    if (
        source_file_row["source_channel"] != SourceChannel.TEAM_BOT.value
        or source_file_row["uploader_id"] != actor_user_id
    ):
        raise RequiredActionConflictError(
            "replacement source_file is not owned by the employee Teams actor",
            job_id=replacement_source_file_id,
            reason_code="replacement_source_file_mismatch",
        )


def _insert_employee_action_resolution_audit(
    connection: Connection,
    *,
    company_id: str,
    actor_id: str,
    job_id: str,
    job_item_id: str,
    object_version: str,
    action_type: RequiredActionType,
    action_token: str,
    source_file_id: str,
    employee_decision: str,
    feedback_note: str | None,
    replacement_source_file_id: str | None,
    outcome: str,
    new_job_id: str | None,
    normalized_payload: dict[str, object],
    normalized_payload_hash: str,
    resume_target: str,
    resolved_at: datetime,
) -> None:
    token_id = safe_action_token_id(action_token)
    reason = {
        **_employee_resolution_payload(
            employee_decision=employee_decision,
            feedback_note=feedback_note,
            replacement_source_file_id=replacement_source_file_id,
            outcome=outcome,
            new_job_id=new_job_id,
            resolved_at=resolved_at,
        ),
        "company_id": company_id,
        "job_id": job_id,
        "job_item_id": job_item_id,
        "current_job_item_id": job_item_id,
        "object_version": object_version,
        "action_type": action_type.value,
        "resume_target": resume_target,
        # 中文说明：audit reason 参与日志/排障检索，不能保存 raw action_token。
        # 用稳定哈希 token_id 关联同一生命周期，同时避免凭证泄漏。
        "token_id": token_id,
        # 中文说明：storage 层的 legacy lookup 参数仍叫 action_token；这里保存的
        # 不是 raw token，而是同一个安全 token_id，兼容旧字段同时避免凭证泄漏。
        "action_token": token_id,
        "source_file_id": source_file_id,
        "actor_id": actor_id,
        "actor_role": "employee",
        "auth_channel": Channel.TEAM_BOT.value,
        "job_version": normalized_payload.get("job_version"),
        "message_version": normalized_payload.get("message_version"),
        "normalized_payload": normalized_payload,
        "normalized_payload_hash": normalized_payload_hash,
    }
    _insert_audit_log(
        connection,
        company_id=company_id,
        actor_id=actor_id,
        actor_role="employee",
        action=EMPLOYEE_RESOLUTION_AUDIT_ACTION,
        object_type="job",
        object_id=job_id,
        request_source=RequestSource.BOT_CARD,
        job_id=job_id,
        reason=json.dumps(reason, ensure_ascii=True, sort_keys=True),
        created_at=resolved_at,
    )


def _employee_resolution_payload(
    *,
    employee_decision: str,
    feedback_note: str | None,
    replacement_source_file_id: str | None,
    outcome: str,
    new_job_id: str | None,
    resolved_at: datetime,
) -> dict[str, object]:
    return {
        "schema": EMPLOYEE_RESOLUTION_SCHEMA,
        "decision": employee_decision,
        "feedback_note": feedback_note.strip() if feedback_note else None,
        "has_replacement": replacement_source_file_id is not None,
        "replacement_source_file_id": replacement_source_file_id,
        "outcome": outcome,
        "new_job_id": new_job_id,
        "resolved_at": _isoformat(resolved_at),
    }

def _employee_handoff_summary(
    *,
    decision: str,
    feedback_note: str | None,
) -> str:
    if decision == "correct":
        return "employee confirmed OCR looks correct; finance confirmation required"
    if feedback_note:
        return f"employee reported OCR issue; finance review required: {feedback_note.strip()}"
    return "employee reported OCR issue; finance review required"
