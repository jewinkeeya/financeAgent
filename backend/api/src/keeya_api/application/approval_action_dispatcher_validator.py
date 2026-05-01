from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.task_action_token_validator import (
    ACTION_TOKEN_PAYLOAD_REQUIRED_FIELDS,
    ActionTokenContext,
    ValidationError,
    validate_action_token,
)
from keeya_api.infra.database import get_engine
from keeya_domain import Channel, TaskState
from keeya_teams_bot.action_callback import TeamsActionHandlerResult
from keeya_teams_bot.cards import build_teams_action_error_card
from migrations.schema import job_items, jobs, notifications


def action_token_required_fields() -> tuple[str, ...]:
    """集中声明 Teams approval action token 校验需要的 payload 字段。"""

    return tuple(dict.fromkeys((*ACTION_TOKEN_PAYLOAD_REQUIRED_FIELDS, "message_version")))


def validate_action_token_payload(
    *,
    actor_user_id: str,
    company_id: str,
    payload: Mapping[str, object],
    ticket_id: str,
) -> TeamsActionHandlerResult | None:
    """在审批服务写状态前执行 action token 生命周期校验。

    中文说明：
    current context 必须从 `jobs.current_job_item_id` 指向的 `job_items` 读取。
    这样伪造 token、旧 job_version、非当前 job_item 都会在审批服务写状态前
    被拒绝，Teams payload 不能自己声明“我是当前 token”。
    """

    required_fields = action_token_required_fields()
    expires_at = datetime_value(payload.get("expires_at"))
    if expires_at is None:
        return invalid_payload(["expires_at"])
    try:
        token_context = ActionTokenContext(
            action_token=str(payload["action_token"]),
            job_version=int(payload["job_version"]),
            object_version=str(payload["object_version"]),
            actor_role=str(payload["actor_role"]),
            expires_at=expires_at,
            required_fields=required_fields,
        )
    except (KeyError, TypeError, ValueError):
        return invalid_payload(["action_token", "job_version", "object_version", "actor_role"])
    current_context, current_reason = load_current_action_token_context(
        actor_user_id=actor_user_id,
        company_id=company_id,
        payload=payload,
        ticket_id=ticket_id,
        required_fields=required_fields,
    )
    if current_context is None:
        return token_failure_reason(current_reason or "action_token_mismatch")
    outcome = validate_action_token(
        token_context,
        current_context,
        datetime.now(UTC),
        payload,
    )
    if outcome.is_valid:
        return None
    return token_failure(outcome.error)


def current_action_token_failure_reason(
    *,
    actor_user_id: str,
    company_id: str,
    payload: Mapping[str, object],
    ticket_id: str,
) -> str | None:
    """CAS 失败后重新读取当前任务，用于区分 replay 与并发 lock_lost。"""

    _, reason = load_current_action_token_context(
        actor_user_id=actor_user_id,
        company_id=company_id,
        payload=payload,
        ticket_id=ticket_id,
        required_fields=action_token_required_fields(),
    )
    return reason


def load_current_action_token_context(
    *,
    actor_user_id: str,
    company_id: str,
    payload: Mapping[str, object],
    ticket_id: str,
    required_fields: tuple[str, ...],
) -> tuple[ActionTokenContext | None, str | None]:
    """从持久化当前任务项恢复 action token 真相源。"""

    job_id = string_value(payload.get("job_id"))
    job_item_id = string_value(payload.get("job_item_id"))
    action_type = string_value(payload.get("action_type"))
    resume_target = string_value(payload.get("resume_target"))
    if not job_id or not job_item_id:
        return None, "invalid_action_payload"
    latest_message_version: int | None = None
    with get_engine().begin() as connection:
        row = (
            connection.execute(
                jobs.join(job_items, jobs.c.current_job_item_id == job_items.c.id)
                .select()
                .with_only_columns(
                    jobs.c.id.label("job_id"),
                    jobs.c.business_ref_type,
                    jobs.c.business_ref_id,
                    jobs.c.task_state.label("job_task_state"),
                    jobs.c.required_actor_ref,
                    jobs.c.required_actor_role,
                    jobs.c.superseded_by_job_id,
                    jobs.c.source_channel,
                    jobs.c.job_type,
                    job_items.c.id.label("job_item_id"),
                    job_items.c.job_version,
                    job_items.c.task_state.label("job_item_task_state"),
                    job_items.c.action_token,
                    job_items.c.action_expires_at,
                    job_items.c.blocked_action_type,
                    job_items.c.resume_target,
                )
                .where(
                    jobs.c.company_id == company_id,
                    jobs.c.id == job_id,
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is not None:
            latest_message_version = latest_message_version_for_action(
                connection=connection,
                company_id=company_id,
                job_id=job_id,
                actor_user_id=actor_user_id,
            )
    if row is None:
        return None, "action_token_mismatch"
    if string_value(row.get("superseded_by_job_id")) is not None:
        return None, "superseded"
    if (
        str(row["job_task_state"]) != TaskState.REQUIRES_USER_ACTION.value
        or str(row["job_item_task_state"]) != TaskState.REQUIRES_USER_ACTION.value
    ):
        if row.get("action_token") is None:
            return None, "lock_lost" if _row_is_running(row) else "replay_rejected"
        if _row_is_running(row):
            return None, "lock_lost"
        return None, "late_action_rejected"
    required_actor_ref = string_value(row.get("required_actor_ref"))
    if required_actor_ref and required_actor_ref != actor_user_id:
        return None, "wrong_actor_rejected"
    if str(row["job_item_id"]) != job_item_id:
        return None, "job_item_mismatch"
    if (
        str(row["business_ref_type"]) != "approval_ticket"
        or str(row["business_ref_id"]) != ticket_id
    ):
        return None, "payload_mismatch"
    blocked_action_type = string_value(row.get("blocked_action_type"))
    if blocked_action_type and blocked_action_type != action_type:
        return None, "action_type_mismatch"
    current_resume_target = string_value(row.get("resume_target"))
    if current_resume_target and current_resume_target != resume_target:
        return None, "resume_target_mismatch"
    action_token = string_value(row.get("action_token"))
    expires_at = datetime_value(row.get("action_expires_at"))
    if not action_token or expires_at is None:
        return None, "revoked"
    if submitted_version_is_stale(
        row=row,
        payload=payload,
        latest_message_version=latest_message_version,
    ):
        return None, "version_mismatch_rejected"
    return (
        ActionTokenContext(
            action_token=action_token,
            job_version=int(row["job_version"]),
            object_version=expected_approval_object_version(row),
            actor_role=string_value(row.get("required_actor_role")) or str(payload["actor_role"]),
            expires_at=expires_at,
            required_fields=required_fields,
        ),
        None,
    )


def latest_message_version_for_action(
    *,
    connection: Connection,
    company_id: str,
    job_id: str,
    actor_user_id: str,
) -> int | None:
    """读取当前 Teams 收件人的最新 message_version；没有通知时不阻断 legacy smoke。"""

    value = (
        connection.execute(
            select(notifications.c.message_version)
            .where(
                notifications.c.company_id == company_id,
                notifications.c.job_id == job_id,
                notifications.c.recipient_id == actor_user_id,
                notifications.c.channel == Channel.TEAM_BOT.value,
            )
            .order_by(notifications.c.message_version.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )
    return int(value) if value is not None else None


def submitted_version_is_stale(
    *,
    row: RowMapping,
    payload: Mapping[str, object],
    latest_message_version: int | None,
) -> bool:
    """校验 approval card 的 job/message/object version 是否仍是当前轮次。"""

    submitted_job_version = int_value(payload.get("job_version"))
    if submitted_job_version != int(row["job_version"]):
        return True
    if latest_message_version is not None and int_value(payload.get("message_version")) != (
        latest_message_version
    ):
        return True
    return string_value(payload.get("object_version")) != expected_approval_object_version(row)


def expected_approval_object_version(row: RowMapping) -> str:
    return f"approval_ticket_v{int(row['job_version'])}"


def token_failure(error: ValidationError | None) -> TeamsActionHandlerResult:
    reason_code = {
        ValidationError.MISSING_REQUIRED_FIELD: "invalid_action_payload",
        ValidationError.STALE_JOB_VERSION: "version_mismatch_rejected",
        ValidationError.ACTION_TOKEN_MISMATCH: "action_token_mismatch",
        ValidationError.ACTION_TOKEN_CONSUMED: "replay_rejected",
        ValidationError.ACTION_EXPIRED: "expired",
        ValidationError.ACTOR_ROLE_FORBIDDEN: "wrong_actor_rejected",
    }.get(error, "approval_action_conflict")
    return TeamsActionHandlerResult(
        status="failed",
        reason_code=reason_code,
        card=build_teams_action_error_card(
            reason_code=reason_code,
            title="Approval action token is not valid",
            body="Open the latest approval task before retrying.",
        ),
    )


def token_failure_reason(reason_code: str) -> TeamsActionHandlerResult:
    return TeamsActionHandlerResult(
        status="failed",
        reason_code=reason_code,
        card=build_teams_action_error_card(
            reason_code=reason_code,
            title="Approval action token is not current",
            body="Open the latest approval task before retrying.",
        ),
    )


def failed_from_http_error(
    *,
    error: HTTPException,
    action_type: str,
    ticket_id: str,
) -> TeamsActionHandlerResult:
    reason_code = reason_code_from_http_error(error)
    return TeamsActionHandlerResult(
        status="failed",
        reason_code=reason_code,
        card=build_teams_action_error_card(
            reason_code=reason_code,
            title="Approval action was not applied",
            body="Open the latest approval detail before retrying this action.",
            details={
                "action_type": action_type,
                "ticket_id": ticket_id,
            },
        ),
    )


def reason_code_from_http_error(error: HTTPException) -> str:
    detail = error.detail
    if isinstance(detail, Mapping):
        reason_code = string_value(detail.get("reason_code"))
        if reason_code:
            return reason_code
    if error.status_code == 403:
        return "actor_role_forbidden"
    if error.status_code == 404:
        return "approval_ticket_missing"
    if error.status_code == 422:
        return "invalid_action_payload"
    return "approval_action_conflict"


def invalid_payload(invalid_fields: list[str]) -> TeamsActionHandlerResult:
    return TeamsActionHandlerResult(
        status="failed",
        reason_code="invalid_action_payload",
        card=build_teams_action_error_card(
            reason_code="invalid_action_payload",
            title="Approval payload is invalid",
            body="Open the latest approval task before retrying.",
            details={"invalid_fields": invalid_fields},
        ),
    )


def string_value(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def datetime_value(value: object) -> datetime | None:
    text = string_value(value)
    if text is None:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def int_value(value: object) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def mapping_value(value: object) -> Mapping[str, object] | None:
    return value if isinstance(value, Mapping) else None


def string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        normalized = value.strip()
        return [normalized] if normalized else []
    if isinstance(value, (list, tuple, set, frozenset)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _row_is_running(row: RowMapping) -> bool:
    return (
        str(row["job_task_state"]) == TaskState.RUNNING.value
        or str(row["job_item_task_state"]) == TaskState.RUNNING.value
    )


__all__ = [
    "action_token_required_fields",
    "current_action_token_failure_reason",
    "datetime_value",
    "failed_from_http_error",
    "int_value",
    "invalid_payload",
    "load_current_action_token_context",
    "mapping_value",
    "string_list",
    "string_value",
    "token_failure_reason",
    "validate_action_token_payload",
]
