from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from keeya_api.infra.task_notification_store import (
    TaskNotificationDeliveryLog,
    append_task_notification_delivery_log,
    build_task_notification_dedupe_key,
    insert_task_notification,
    load_latest_task_notification_delivery_log,
    load_task_notification_by_dedupe_key,
)
from migrations.schema import approval_tickets, jobs, notification_logs, notifications

APPROVAL_RESULT_NOTIFICATION_JOB_TYPE = "approval_result_notification"
APPROVAL_NOTIFICATION_OBJECT_TYPE = "approval_ticket"
APPROVAL_NOTIFICATION_MESSAGE_VERSION = 1
APPROVAL_NOTIFICATION_MAX_ATTEMPTS = 3
APPROVAL_NOTIFICATION_RETRY_DELAYS = (
    timedelta(minutes=5),
    timedelta(minutes=30),
)
APPROVAL_NOTIFICATION_SENT_STATUS = "sent"
APPROVAL_NOTIFICATION_FINAL_FAILED_STATUS = "final_failed"


@dataclass(frozen=True, slots=True)
class ApprovalNotificationDeliveryDecision:
    notification_id: str
    dedupe_key: str
    should_send: bool
    latest_status: str | None
    retry_count: int


@dataclass(frozen=True, slots=True)
class ApprovalEmailRetryCandidate:
    notification_id: str
    dedupe_key: str
    company_id: str
    ticket_id: str
    event_type: str
    receiver: str
    summary: str
    latest_attempt: int
    ticket_type: str | None
    amount_minor: int | None
    currency: str | None
    current_status: str | None


def prepare_approval_notification_delivery(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
    event_type: str,
    channel: str,
    receiver: str,
    summary: str,
    source_channel: str,
    notification_id: str | None = None,
    created_at: datetime | None = None,
    max_attempts: int = APPROVAL_NOTIFICATION_MAX_ATTEMPTS,
) -> ApprovalNotificationDeliveryDecision:
    """为审批结果通知创建或复用幂等投递记录。

    中文注释：
    PRD 里的 `approval_notify_log` 在当前仓库用 `notifications` +
    `notification_logs` 承载。这里先写一条 attempt=0 的 queued 日志作为
    “已进入投递队列”的审计锚点；真正发送结果再追加 attempt>=1 的 sent/failed
    日志。这样即便发送器失败，审批结果通知也不会静默丢失。
    """

    now = _normalize_datetime(created_at or datetime.now(UTC))
    job_id = ensure_approval_notification_job(
        connection,
        company_id=company_id,
        ticket_id=ticket_id,
        event_type=event_type,
        notification_id=notification_id,
        source_channel=source_channel,
        summary=summary,
        max_attempts=max_attempts,
        created_at=now,
    )
    dedupe_key = build_task_notification_dedupe_key(
        job_id=job_id,
        event_type=event_type,
        recipient_id=receiver,
        channel=channel,
        message_version=APPROVAL_NOTIFICATION_MESSAGE_VERSION,
    )
    inserted = insert_task_notification(
        connection,
        job_id=job_id,
        company_id=company_id,
        recipient_id=receiver,
        channel=channel,
        event_type=event_type,
        job_type=APPROVAL_RESULT_NOTIFICATION_JOB_TYPE,
        task_state="succeeded",
        object_type=APPROVAL_NOTIFICATION_OBJECT_TYPE,
        object_id=ticket_id,
        summary=summary,
        required_actor_role=None,
        next_action=None,
        deeplink_url=f"/app/approvals/{ticket_id}",
        deadline_at=None,
        created_at=now,
        message_version=APPROVAL_NOTIFICATION_MESSAGE_VERSION,
        dedupe_key=dedupe_key,
        delivery_status="queued",
        delivered_at=None,
        delivery_attempt=0,
        on_conflict="return_existing",
    )
    if inserted is None:
        existing = load_task_notification_by_dedupe_key(connection, dedupe_key)
        if existing is None:
            raise RuntimeError("approval notification insert returned no record")
        notification_id = str(existing["id"])
    else:
        notification_id = inserted.notification_id

    latest_log = load_latest_task_notification_delivery_log(
        connection,
        dedupe_key=dedupe_key,
    )
    latest_status = latest_log.delivery_status if latest_log is not None else None
    retry_count = _retry_count(latest_log)
    return ApprovalNotificationDeliveryDecision(
        notification_id=notification_id,
        dedupe_key=dedupe_key,
        should_send=_should_send(latest_log, now=now, max_attempts=max_attempts),
        latest_status=latest_status,
        retry_count=retry_count,
    )


def list_due_approval_email_retry_candidates(
    connection: Connection,
    *,
    now: datetime | None = None,
    batch_size: int = 100,
    max_attempts: int = APPROVAL_NOTIFICATION_MAX_ATTEMPTS,
) -> list[ApprovalEmailRetryCandidate]:
    """列出已经到达退避窗口的审批邮件重试候选。"""

    effective_now = _normalize_datetime(now or datetime.now(UTC))
    latest_attempts = (
        select(
            notification_logs.c.dedupe_key.label("dedupe_key"),
            func.max(notification_logs.c.delivery_attempt).label("latest_attempt"),
        )
        .group_by(notification_logs.c.dedupe_key)
        .subquery()
    )
    statement = (
        select(
            notifications.c.id.label("notification_id"),
            notifications.c.dedupe_key,
            notifications.c.company_id,
            notifications.c.recipient_id,
            notifications.c.event_type,
            notifications.c.object_id,
            notifications.c.summary,
            notification_logs.c.delivery_attempt,
            notification_logs.c.created_at.label("latest_log_created_at"),
            approval_tickets.c.ticket_type,
            approval_tickets.c.amount_minor,
            approval_tickets.c.currency,
            approval_tickets.c.status.label("current_status"),
        )
        .select_from(
            notifications.join(
                latest_attempts,
                latest_attempts.c.dedupe_key == notifications.c.dedupe_key,
            )
            .join(
                notification_logs,
                and_(
                    notification_logs.c.dedupe_key == latest_attempts.c.dedupe_key,
                    notification_logs.c.delivery_attempt == latest_attempts.c.latest_attempt,
                ),
            )
            .outerjoin(
                approval_tickets,
                and_(
                    approval_tickets.c.company_id == notifications.c.company_id,
                    approval_tickets.c.id == notifications.c.object_id,
                ),
            )
        )
        .where(
            notifications.c.job_type == APPROVAL_RESULT_NOTIFICATION_JOB_TYPE,
            notifications.c.channel == "email",
            notification_logs.c.delivery_status == "failed",
            notification_logs.c.delivery_attempt < max_attempts,
        )
        .order_by(notification_logs.c.created_at.asc(), notifications.c.id.asc())
        .limit(max(batch_size * 10, batch_size))
    )
    rows = connection.execute(statement).mappings().all()
    candidates: list[ApprovalEmailRetryCandidate] = []
    for row in rows:
        latest_attempt = int(row["delivery_attempt"])
        retry_delay = _retry_delay_after_failure(latest_attempt)
        if retry_delay is None:
            continue
        latest_created_at = _normalize_datetime(row["latest_log_created_at"])
        if effective_now < latest_created_at + retry_delay:
            continue
        # 这里不在 SQL 里硬编码不同 attempt 的 due 条件，是为了让 5 分钟、30 分钟
        # 两段退避策略只维护在一个 Python 常量里，后续调整间隔时不需要同步改 SQL。
        candidates.append(
            ApprovalEmailRetryCandidate(
                notification_id=str(row["notification_id"]),
                dedupe_key=str(row["dedupe_key"]),
                company_id=str(row["company_id"]),
                ticket_id=str(row["object_id"]),
                event_type=str(row["event_type"]),
                receiver=str(row["recipient_id"]),
                summary=str(row["summary"]),
                latest_attempt=latest_attempt,
                ticket_type=_string_or_none(row.get("ticket_type")),
                amount_minor=_int_or_none(row.get("amount_minor")),
                currency=_string_or_none(row.get("currency")),
                current_status=_string_or_none(row.get("current_status")),
            )
        )
        if len(candidates) >= batch_size:
            break
    return candidates


def record_approval_notification_delivery_result(
    connection: Connection,
    *,
    decision: ApprovalNotificationDeliveryDecision,
    sent: bool,
    error_code: str | None = None,
    created_at: datetime | None = None,
    max_attempts: int = APPROVAL_NOTIFICATION_MAX_ATTEMPTS,
) -> TaskNotificationDeliveryLog:
    """追加审批结果通知的真实投递结果。

    中文注释：
    `max_attempts=3` 表示 1 次首次发送 + 2 次重试。失败达到上限时直接写
    `final_failed`，而不是继续留在普通 failed。这样 worker 或人工恢复流程可以
    清楚地区分“还可自动重试”和“需要介入”的记录。
    """

    now = _normalize_datetime(created_at or datetime.now(UTC))
    latest_log = load_latest_task_notification_delivery_log(
        connection,
        dedupe_key=decision.dedupe_key,
    )
    next_attempt = 1 if latest_log is None else latest_log.delivery_attempt + 1
    delivery_status = APPROVAL_NOTIFICATION_SENT_STATUS
    if not sent:
        delivery_status = (
            APPROVAL_NOTIFICATION_FINAL_FAILED_STATUS
            if next_attempt >= max_attempts
            else "failed"
        )
    return append_task_notification_delivery_log(
        connection,
        notification_id=decision.notification_id,
        dedupe_key=decision.dedupe_key,
        delivery_status=delivery_status,
        delivered_at=now if sent else None,
        error_code=None if sent else error_code,
        created_at=now,
    )


def ensure_approval_notification_job(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
    event_type: str,
    notification_id: str | None,
    source_channel: str,
    summary: str,
    max_attempts: int,
    created_at: datetime,
) -> str:
    """创建或复用审批通知专用 job。

    中文注释：
    这里的 job 只作为现有通知表的外键与去重容器，不进入 Pending 待办，也不表达
    审批生命周期。审批状态仍以 `approval_tickets.status` 和状态机结果为准。
    """

    job_dedupe_key = build_approval_notification_job_dedupe_key(
        ticket_id=ticket_id,
        event_type=event_type,
        notification_id=notification_id,
    )
    existing = _load_job_id_by_dedupe_key(
        connection,
        company_id=company_id,
        dedupe_key=job_dedupe_key,
    )
    if existing is not None:
        return existing

    job_id = _stable_id(
        "approval_notify",
        company_id,
        ticket_id,
        event_type,
        notification_id or "legacy",
    )
    values = {
        "id": job_id,
        "company_id": company_id,
        "job_type": APPROVAL_RESULT_NOTIFICATION_JOB_TYPE,
        "source_channel": source_channel[:32] or "approval_service",
        "initiator_id": "system",
        "required_actor_role": None,
        "required_actor_ref": None,
        "business_ref_type": APPROVAL_NOTIFICATION_OBJECT_TYPE,
        "business_ref_id": ticket_id,
        "task_state": "succeeded",
        "verification_status": "pending",
        "dedupe_key": job_dedupe_key,
        "job_version": 1,
        "latest_message": summary,
        "attempt_count": 0,
        "max_attempts": max_attempts,
        "retryable": True,
        "created_at": created_at,
        "updated_at": created_at,
    }
    try:
        with connection.begin_nested():
            connection.execute(jobs.insert().values(**values))
    except IntegrityError:
        existing_after_conflict = _load_job_id_by_dedupe_key(
            connection,
            company_id=company_id,
            dedupe_key=job_dedupe_key,
        )
        if existing_after_conflict is not None:
            return existing_after_conflict
        raise
    return job_id


def build_approval_notification_job_dedupe_key(
    *,
    ticket_id: str,
    event_type: str,
    notification_id: str | None = None,
) -> str:
    if notification_id:
        return f"approval_result_notification:{ticket_id}:{event_type}:{notification_id}"
    return f"approval_result_notification:{ticket_id}:{event_type}"


def _should_send(
    latest_log: TaskNotificationDeliveryLog | None,
    *,
    now: datetime,
    max_attempts: int,
) -> bool:
    if latest_log is None:
        return True
    if latest_log.delivery_status in {
        APPROVAL_NOTIFICATION_SENT_STATUS,
        APPROVAL_NOTIFICATION_FINAL_FAILED_STATUS,
    }:
        return False
    if latest_log.delivery_attempt >= max_attempts:
        return False
    if latest_log.delivery_status != "failed":
        return True

    retry_delay = _retry_delay_after_failure(latest_log.delivery_attempt)
    if retry_delay is None:
        return False
    latest_created_at = _normalize_datetime(latest_log.created_at)
    # 发送策略是“首次立即发送，失败后最多再重试两次”：第 1 次失败后等 5 分钟，
    # 第 2 次失败后等 30 分钟。这里用上一条失败日志的 created_at 计算 due 时间，
    # 不在审批 API 线程里 sleep，因此邮件通道慢或失败都不会阻塞审批状态提交。
    return now >= latest_created_at + retry_delay


def _retry_delay_after_failure(delivery_attempt: int) -> timedelta | None:
    retry_index = delivery_attempt - 1
    if retry_index < 0 or retry_index >= len(APPROVAL_NOTIFICATION_RETRY_DELAYS):
        return None
    return APPROVAL_NOTIFICATION_RETRY_DELAYS[retry_index]


def _retry_count(latest_log: TaskNotificationDeliveryLog | None) -> int:
    if latest_log is None:
        return 0
    return max(latest_log.delivery_attempt - 1, 0)


def _load_job_id_by_dedupe_key(
    connection: Connection,
    *,
    company_id: str,
    dedupe_key: str,
) -> str | None:
    row = (
        connection.execute(
            select(jobs.c.id).where(
                jobs.c.company_id == company_id,
                jobs.c.dedupe_key == dedupe_key,
            )
        )
        .mappings()
        .one_or_none()
    )
    return str(row["id"]) if row is not None else None


def _stable_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256(":".join(parts).encode("utf-8")).hexdigest()[:24]
    return f"{prefix}_{digest}"


def _string_or_none(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalize_datetime(value: object) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("expected datetime value")
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
