from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.infra.task_notification_store import insert_task_notification
from keeya_domain import (
    Channel,
    RequestSource,
    RequiredActionType,
    ShellState,
    SourceChannel,
    TaskState,
    VerificationStatus,
)
from migrations.schema import (
    audit_logs,
    invoices,
    job_items,
    notifications,
    work_items,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    EMPLOYEE_RESOLUTION_AUDIT_ACTION,
    EMPLOYEE_RESOLUTION_SCHEMA,
    OCR_JOB_TYPE,
    OcrJobRecord,
)
from .value_helpers import (
    _build_deeplink,
    _business_state_for_action,
    _isoformat,
)


def _latest_message_version(connection: Connection, job_id: str) -> int:
    # message_version 是动作卡片 CAS 与恢复补通知共用的版本锚点。
    # 下沉到 storage 后，summary/required_actions/employee_actions 都从同一处读取，
    # 避免高层模块互相导入导致循环，同时保持原查询口径不变。
    current = connection.execute(
        select(func.max(notifications.c.message_version)).where(notifications.c.job_id == job_id)
    ).scalar_one()
    if current is None:
        return 1
    return int(current)


def _load_employee_action_resolution_journal(
    connection: Connection,
    *,
    company_id: str,
    job_id: str,
    action_token: str | None = None,
) -> dict[str, Any] | None:
    rows = connection.execute(
        select(audit_logs.c.reason)
        .where(
            audit_logs.c.company_id == company_id,
            audit_logs.c.job_id == job_id,
            audit_logs.c.action == EMPLOYEE_RESOLUTION_AUDIT_ACTION,
        )
        .order_by(audit_logs.c.created_at.desc())
    ).mappings().all()
    for row in rows:
        reason = _parse_employee_resolution_reason(row["reason"])
        if reason is None:
            continue
        if action_token is not None and reason.get("action_token") != action_token:
            continue
        return reason
    return None


def _parse_employee_resolution_reason(value: object) -> dict[str, Any] | None:
    if not isinstance(value, str):
        return None
    try:
        payload = json.loads(value)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or payload.get("schema") != EMPLOYEE_RESOLUTION_SCHEMA:
        return None
    # resolution journal 是 employee action 的幂等来源。
    # 摘要恢复只能信任结构完整的 audit reason，避免单条坏数据让任务列表序列化失败。
    if payload.get("decision") not in {"correct", "incorrect"}:
        return None
    if not isinstance(payload.get("has_replacement"), bool):
        return None
    if payload.get("outcome") not in {"finance_handoff", "replacement_submitted"}:
        return None
    if not isinstance(payload.get("resolved_at"), str):
        return None
    if not isinstance(payload.get("normalized_payload_hash"), str):
        return None
    if not isinstance(payload.get("normalized_payload"), dict):
        return None
    for optional_string_field in (
        "feedback_note",
        "replacement_source_file_id",
        "new_job_id",
    ):
        field_value = payload.get(optional_string_field)
        if field_value is not None and not isinstance(field_value, str):
            return None
    for optional_int_field in ("job_version", "message_version"):
        field_value = payload.get(optional_int_field)
        if field_value is not None and not isinstance(field_value, int):
            return None
    return payload

def _load_latest_employee_resolution_payload(
    connection: Connection,
    *,
    company_id: str,
    job_id: str,
) -> dict[str, Any] | None:
    reason = _load_employee_action_resolution_journal(
        connection,
        company_id=company_id,
        job_id=job_id,
    )
    if reason is None:
        return None
    return {
        "schema": EMPLOYEE_RESOLUTION_SCHEMA,
        "decision": reason.get("decision"),
        "feedback_note": reason.get("feedback_note"),
        "has_replacement": bool(reason.get("has_replacement")),
        "replacement_source_file_id": reason.get("replacement_source_file_id"),
        "outcome": reason.get("outcome"),
        "new_job_id": reason.get("new_job_id"),
        "resolved_at": reason.get("resolved_at"),
    }

def _row_to_job_record(row: RowMapping | dict[str, Any]) -> OcrJobRecord:
    return OcrJobRecord(
        job_id=row["id"],
        company_id=row["company_id"],
        source_file_id=row["business_ref_id"],
        source_channel=SourceChannel(row["source_channel"]),
        initiator_id=row["initiator_id"],
        task_state=TaskState(row["task_state"]),
        verification_status=VerificationStatus(row["verification_status"]),
        job_version=int(row["job_version"]),
        created_at=_isoformat(row["created_at"]),
        current_job_item_id=row["current_job_item_id"],
    )


def _load_job_item_map(connection: Connection, job_id: str) -> dict[str, dict[str, Any]]:
    rows = connection.execute(
        select(job_items).where(job_items.c.job_id == job_id)
    ).mappings().all()
    return {str(row["item_key"]): dict(row) for row in rows}


def _upsert_invoice(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    verification_status: VerificationStatus,
    confirmation_status: str,
    now: datetime,
) -> str:
    existing = connection.execute(
        select(invoices).where(
            invoices.c.company_id == company_id,
            invoices.c.source_file_id == source_file_id,
        )
    ).mappings().one_or_none()
    values: dict[str, object] = {
        "verification_status": verification_status.value,
        "confirmation_status": confirmation_status,
        "updated_at": now,
    }
    if confirmation_status == "confirmed":
        # 中文注释：`confirmation_status=confirmed` 表示 OCR checker 已经允许
        # confirmed_fields_json 成为凭证可信解释；同步 `invoice_status` 只修正
        # 发票主表展示/查询状态，不代表 PRD09 对账或付款流程已经开始。
        values["invoice_status"] = "confirmed"
    if existing is not None:
        connection.execute(
            update(invoices)
            .where(invoices.c.id == existing["id"])
            .values(**values)
        )
        return str(existing["id"])

    invoice_id = str(uuid4())
    connection.execute(
        invoices.insert().values(
            id=invoice_id,
            company_id=company_id,
            source_file_id=source_file_id,
            **values,
            created_at=now,
        )
    )
    return invoice_id


def _create_or_replace_work_item(
    connection: Connection,
    *,
    job_id: str,
    company_id: str,
    invoice_id: str,
    action_type: RequiredActionType,
    summary: str,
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
        "object_type": "invoice",
        "object_id": invoice_id,
        "shell_state": ShellState.INBOX.value,
        "business_state": _business_state_for_action(action_type).value,
        "required_action_type": action_type.value,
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
    required_actor_role: str | None,
    next_action: str | None,
    deadline_at: datetime | None,
    deeplink_url: str | None,
) -> None:
    # OCR 仍负责决定任务类型、可见角色、动作和 deeplink；消息版本、
    # dedupe_key 与 delivery log 的原子写入统一交给共享 store，避免各任务流
    # 分别实现通知幂等边界后出现版本递增或孤儿 log 语义漂移。
    insert_task_notification(
        connection,
        job_id=job_id,
        company_id=company_id,
        recipient_id=recipient_id,
        channel=channel.value,
        event_type=event_type,
        job_type=OCR_JOB_TYPE,
        task_state=task_state.value,
        object_type=object_type,
        object_id=object_id,
        summary=summary,
        required_actor_role=required_actor_role,
        next_action=next_action,
        deeplink_url=deeplink_url,
        deadline_at=deadline_at,
    )


def _insert_audit_log(
    connection: Connection,
    *,
    company_id: str,
    actor_id: str,
    actor_role: str | None,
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
