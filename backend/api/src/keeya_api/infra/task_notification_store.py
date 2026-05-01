from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import IntegrityError

from migrations.schema import notification_logs, notifications

TaskNotificationConflictMode = Literal["raise", "return_none", "return_existing"]


class _UnsetDeliveredAt:
    pass


_DELIVERED_AT_UNSET = _UnsetDeliveredAt()


@dataclass(frozen=True, slots=True)
class InsertedTaskNotification:
    notification_id: str
    job_id: str
    recipient_id: str
    channel: str
    event_type: str
    message_version: int
    dedupe_key: str
    summary: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class TaskNotificationDeliveryLog:
    notification_id: str
    delivery_status: str
    dedupe_key: str
    delivery_attempt: int
    delivered_at: datetime | None
    error_code: str | None
    created_at: datetime


def next_task_message_version(connection: Connection, job_id: str) -> int:
    current = connection.execute(
        select(func.max(notifications.c.message_version)).where(notifications.c.job_id == job_id)
    ).scalar_one()
    if current is None:
        return 1
    return int(current) + 1


def latest_task_message_version(connection: Connection, job_id: str) -> int:
    current = connection.execute(
        select(func.max(notifications.c.message_version)).where(notifications.c.job_id == job_id)
    ).scalar_one()
    if current is None:
        return 1
    return int(current)


def build_task_notification_dedupe_key(
    *,
    job_id: str,
    event_type: str,
    recipient_id: str,
    channel: str,
    message_version: int,
) -> str:
    return f"{job_id}:{event_type}:{recipient_id}:{channel}:{message_version}"


def load_task_notification_by_dedupe_key(
    connection: Connection,
    dedupe_key: str,
) -> RowMapping | None:
    return (
        connection.execute(select(notifications).where(notifications.c.dedupe_key == dedupe_key))
        .mappings()
        .one_or_none()
    )


def load_latest_task_notification_delivery_log(
    connection: Connection,
    *,
    dedupe_key: str,
) -> TaskNotificationDeliveryLog | None:
    """读取同一通知去重键下最新一次投递日志。

    中文注释：
    approval 结果通知的重试必须复用同一个 `notifications.dedupe_key`，因此恢复
    或重试前不能只看通知主表是否存在，还要读取最新投递状态来判断是否已经送达、
    是否仍可重试，或是否已经进入最终失败。
    """

    row = (
        connection.execute(
            select(notification_logs)
            .where(notification_logs.c.dedupe_key == dedupe_key)
            .order_by(
                notification_logs.c.delivery_attempt.desc(),
                notification_logs.c.created_at.desc(),
            )
            .limit(1)
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    return _delivery_log_from_row(row)


def append_task_notification_delivery_log(
    connection: Connection,
    *,
    notification_id: str,
    dedupe_key: str,
    delivery_status: str,
    delivered_at: datetime | None | _UnsetDeliveredAt = _DELIVERED_AT_UNSET,
    error_code: str | None = None,
    created_at: datetime | None = None,
) -> TaskNotificationDeliveryLog:
    """追加同一通知的投递 attempt 日志。

    中文注释：
    `notifications` 只表达“这条用户通知计划存在且幂等”，真实投递结果必须追加到
    `notification_logs`。这里统一计算下一次 attempt，避免邮件、Teams、worker
    恢复各自手写递增逻辑后出现 retry_count 口径不一致。
    """

    now = _normalize_datetime(created_at or datetime.now(UTC))
    current_attempt = connection.execute(
        select(func.max(notification_logs.c.delivery_attempt)).where(
            notification_logs.c.dedupe_key == dedupe_key
        )
    ).scalar_one()
    next_attempt = 1 if current_attempt is None else int(current_attempt) + 1
    effective_delivered_at = (
        now if isinstance(delivered_at, _UnsetDeliveredAt) else delivered_at
    )
    values = {
        "id": str(uuid4()),
        "notification_id": notification_id,
        "delivery_status": delivery_status,
        "dedupe_key": dedupe_key,
        "delivery_attempt": next_attempt,
        "delivered_at": effective_delivered_at,
        "error_code": error_code,
        "created_at": now,
    }
    connection.execute(notification_logs.insert().values(**values))
    return _delivery_log_from_row(values)


def insert_task_notification(
    connection: Connection,
    *,
    job_id: str,
    company_id: str,
    recipient_id: str,
    channel: str,
    event_type: str,
    job_type: str,
    task_state: str,
    object_type: str,
    object_id: str,
    summary: str,
    required_actor_role: str | None,
    next_action: str | None,
    deeplink_url: str | None,
    deadline_at: datetime | None,
    created_at: datetime | None = None,
    message_version: int | None = None,
    dedupe_key: str | None = None,
    delivery_status: str = "logged",
    delivered_at: datetime | None | _UnsetDeliveredAt = _DELIVERED_AT_UNSET,
    delivery_attempt: int = 1,
    error_code: str | None = None,
    on_conflict: TaskNotificationConflictMode = "raise",
) -> InsertedTaskNotification | None:
    now = _normalize_datetime(created_at or datetime.now(UTC))
    effective_message_version = (
        next_task_message_version(connection, job_id)
        if message_version is None
        else int(message_version)
    )
    effective_dedupe_key = dedupe_key or build_task_notification_dedupe_key(
        job_id=job_id,
        event_type=event_type,
        recipient_id=recipient_id,
        channel=channel,
        message_version=effective_message_version,
    )
    notification_id = str(uuid4())

    # `notifications.dedupe_key` 是任务消息写入的最终幂等栅栏。
    # 所有调用方统一走这里，才能保证重复命中唯一键时不会先写 log、后发现
    # 主消息失败，从而留下无法关联到真实通知的投递记录。
    try:
        if on_conflict == "raise":
            connection.execute(
                notifications.insert().values(
                    **_notification_values(
                        notification_id=notification_id,
                        company_id=company_id,
                        job_id=job_id,
                        recipient_id=recipient_id,
                        channel=channel,
                        event_type=event_type,
                        job_type=job_type,
                        task_state=task_state,
                        object_type=object_type,
                        object_id=object_id,
                        summary=summary,
                        required_actor_role=required_actor_role,
                        next_action=next_action,
                        deeplink_url=deeplink_url,
                        deadline_at=deadline_at,
                        message_version=effective_message_version,
                        dedupe_key=effective_dedupe_key,
                        created_at=now,
                    )
                )
            )
        else:
            # 恢复补写和 reminder worker 会在并发 tick 下撞同一
            # dedupe_key；savepoint 让唯一键冲突只回滚这一条 insert，不污染
            # 外层任务事务，调用方可以继续读取既有通知并保持幂等。
            with connection.begin_nested():
                connection.execute(
                    notifications.insert().values(
                        **_notification_values(
                            notification_id=notification_id,
                            company_id=company_id,
                            job_id=job_id,
                            recipient_id=recipient_id,
                            channel=channel,
                            event_type=event_type,
                            job_type=job_type,
                            task_state=task_state,
                            object_type=object_type,
                            object_id=object_id,
                            summary=summary,
                            required_actor_role=required_actor_role,
                            next_action=next_action,
                            deeplink_url=deeplink_url,
                            deadline_at=deadline_at,
                            message_version=effective_message_version,
                            dedupe_key=effective_dedupe_key,
                            created_at=now,
                        )
                    )
                )
    except IntegrityError:
        if on_conflict == "return_none":
            return None
        if on_conflict == "return_existing":
            existing = load_task_notification_by_dedupe_key(connection, effective_dedupe_key)
            if existing is not None:
                return _inserted_from_row(existing)
        raise

    effective_delivered_at = (
        now if isinstance(delivered_at, _UnsetDeliveredAt) else delivered_at
    )
    # delivery log 只在主消息插入成功之后写入。恢复补写可以显式
    # 传入 `delivered_at=None`，表示系统补齐兼容消息，而不是重新完成一次投递。
    connection.execute(
        notification_logs.insert().values(
            id=str(uuid4()),
            notification_id=notification_id,
            delivery_status=delivery_status,
            dedupe_key=effective_dedupe_key,
            delivery_attempt=delivery_attempt,
            delivered_at=effective_delivered_at,
            error_code=error_code,
            created_at=now,
        )
    )
    return InsertedTaskNotification(
        notification_id=notification_id,
        job_id=job_id,
        recipient_id=recipient_id,
        channel=channel,
        event_type=event_type,
        message_version=effective_message_version,
        dedupe_key=effective_dedupe_key,
        summary=summary,
        created_at=now,
    )


def _notification_values(
    *,
    notification_id: str,
    company_id: str,
    job_id: str,
    recipient_id: str,
    channel: str,
    event_type: str,
    job_type: str,
    task_state: str,
    object_type: str,
    object_id: str,
    summary: str,
    required_actor_role: str | None,
    next_action: str | None,
    deeplink_url: str | None,
    deadline_at: datetime | None,
    message_version: int,
    dedupe_key: str,
    created_at: datetime,
) -> dict[str, object]:
    return {
        "id": notification_id,
        "company_id": company_id,
        "job_id": job_id,
        "recipient_id": recipient_id,
        "channel": channel,
        "event_type": event_type,
        "job_type": job_type,
        "task_state": task_state,
        "object_type": object_type,
        "object_id": object_id,
        "summary": summary,
        "required_actor_role": required_actor_role,
        "next_action": next_action,
        "deeplink_url": deeplink_url,
        "deadline_at": deadline_at,
        "message_version": message_version,
        "dedupe_key": dedupe_key,
        "created_at": created_at,
    }


def _inserted_from_row(row: RowMapping) -> InsertedTaskNotification:
    return InsertedTaskNotification(
        notification_id=str(row["id"]),
        job_id=str(row["job_id"]),
        recipient_id=str(row["recipient_id"]),
        channel=str(row["channel"]),
        event_type=str(row["event_type"]),
        message_version=int(row["message_version"]),
        dedupe_key=str(row["dedupe_key"]),
        summary=str(row["summary"]),
        created_at=_normalize_datetime(row["created_at"]),
    )


def _delivery_log_from_row(row: RowMapping | dict[str, object]) -> TaskNotificationDeliveryLog:
    return TaskNotificationDeliveryLog(
        notification_id=str(row["notification_id"]),
        delivery_status=str(row["delivery_status"]),
        dedupe_key=str(row["dedupe_key"]),
        delivery_attempt=int(row["delivery_attempt"]),
        delivered_at=_optional_datetime(row.get("delivered_at")),
        error_code=str(row["error_code"]) if row.get("error_code") is not None else None,
        created_at=_normalize_datetime(row["created_at"]),
    )


def _normalize_datetime(value: object) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("expected datetime value")
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _optional_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    return _normalize_datetime(value)
