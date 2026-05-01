from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

from sqlalchemy import Select, func, select
from sqlalchemy.engine import Connection, RowMapping

from keeya_teams_bot.cards import build_notification_card
from migrations.schema import notification_logs, notifications, teams_user_bindings

TEAM_BOT_CHANNEL = "team_bot"
DELIVERY_STATUS_SENT = "sent"
DELIVERY_STATUS_FAILED = "failed"
ERROR_CONVERSATION_REFERENCE_MISSING = "teams_conversation_reference_missing"
ERROR_SEND_FAILED = "teams_send_failed"


class TeamsNotificationSendError(RuntimeError):
    """Raised when the Teams sender fails after receiving a valid delivery candidate."""


class TeamsNotificationSender(Protocol):
    def send_notification(
        self,
        *,
        service_url: str,
        conversation_id: str,
        bot_id: str | None,
        card: dict[str, object],
    ) -> None:
        """Send one card through a concrete Teams Bot transport."""


@dataclass(frozen=True, slots=True)
class TeamsNotificationDeliveryResult:
    scanned_count: int
    sent_count: int
    failed_count: int
    skipped_count: int


@dataclass(frozen=True, slots=True)
class _TeamsDeliveryCandidate:
    notification_id: str
    dedupe_key: str
    summary: str
    conversation_reference: object
    teams_conversation_id: str | None


def deliver_pending_team_bot_notifications(
    connection: Connection,
    *,
    sender: TeamsNotificationSender,
    now: datetime | None = None,
    limit: int = 50,
    max_failed_attempts: int = 3,
) -> TeamsNotificationDeliveryResult:
    effective_now = _normalize_datetime(now or datetime.now(UTC))
    candidates = _load_pending_candidates(
        connection,
        limit=limit,
        max_failed_attempts=max_failed_attempts,
    )
    sent_count = 0
    failed_count = 0
    skipped_count = 0

    for candidate in candidates:
        conversation = _resolve_conversation(candidate)
        if conversation is None:
            # Teams 绑定缺少 conversation reference 时不能假装发送成功。
            # 这里追加 failed log，保留后续补齐绑定后重试的审计线索，同时不修改
            # notifications 主记录，避免破坏任务消息的业务真相。
            _record_delivery_log(
                connection,
                candidate=candidate,
                delivery_status=DELIVERY_STATUS_FAILED,
                error_code=ERROR_CONVERSATION_REFERENCE_MISSING,
                now=effective_now,
            )
            failed_count += 1
            continue

        raw_card = build_notification_card(
            candidate.summary,
            f"/teams/tasks/{candidate.notification_id}",
        )
        card: dict[str, object] = {key: value for key, value in raw_card.items()}
        try:
            sender.send_notification(
                service_url=conversation.service_url,
                conversation_id=conversation.conversation_id,
                bot_id=conversation.bot_id,
                card=card,
            )
        except TeamsNotificationSendError:
            # 真实发送器失败只追加 failed delivery log，不回滚已创建的
            # task message；下一轮 delivery 仍可根据 sent log 缺失和失败次数重试。
            _record_delivery_log(
                connection,
                candidate=candidate,
                delivery_status=DELIVERY_STATUS_FAILED,
                error_code=ERROR_SEND_FAILED,
                now=effective_now,
            )
            failed_count += 1
            continue

        _record_delivery_log(
            connection,
            candidate=candidate,
            delivery_status=DELIVERY_STATUS_SENT,
            error_code=None,
            now=effective_now,
        )
        sent_count += 1

    return TeamsNotificationDeliveryResult(
        scanned_count=len(candidates),
        sent_count=sent_count,
        failed_count=failed_count,
        skipped_count=skipped_count,
    )


def _load_pending_candidates(
    connection: Connection,
    *,
    limit: int,
    max_failed_attempts: int,
) -> list[_TeamsDeliveryCandidate]:
    sent_exists = (
        select(notification_logs.c.id)
        .where(
            notification_logs.c.notification_id == notifications.c.id,
            notification_logs.c.delivery_status == DELIVERY_STATUS_SENT,
        )
        .exists()
    )
    failed_count = (
        select(func.count())
        .select_from(notification_logs)
        .where(
            notification_logs.c.notification_id == notifications.c.id,
            notification_logs.c.delivery_status == DELIVERY_STATUS_FAILED,
        )
        .scalar_subquery()
    )
    statement: Select[tuple[Any, ...]] = (
        select(
            notifications.c.id.label("notification_id"),
            notifications.c.dedupe_key,
            notifications.c.summary,
            teams_user_bindings.c.conversation_reference,
            teams_user_bindings.c.teams_conversation_id,
        )
        .select_from(
            notifications.outerjoin(
                teams_user_bindings,
                (teams_user_bindings.c.company_id == notifications.c.company_id)
                & (teams_user_bindings.c.user_id == notifications.c.recipient_id),
            )
        )
        .where(
            notifications.c.channel == TEAM_BOT_CHANNEL,
            ~sent_exists,
            failed_count < max_failed_attempts,
        )
        .order_by(notifications.c.created_at.asc(), notifications.c.id.asc())
        .limit(limit)
    )
    rows = connection.execute(statement).mappings().all()
    return [_candidate_from_row(row) for row in rows]


def _candidate_from_row(row: RowMapping) -> _TeamsDeliveryCandidate:
    return _TeamsDeliveryCandidate(
        notification_id=str(row["notification_id"]),
        dedupe_key=str(row["dedupe_key"]),
        summary=str(row["summary"]),
        conversation_reference=row["conversation_reference"],
        teams_conversation_id=(
            str(row["teams_conversation_id"]) if row["teams_conversation_id"] is not None else None
        ),
    )


@dataclass(frozen=True, slots=True)
class _ConversationTarget:
    service_url: str
    conversation_id: str
    bot_id: str | None


def _resolve_conversation(candidate: _TeamsDeliveryCandidate) -> _ConversationTarget | None:
    reference = _normalize_conversation_reference(candidate.conversation_reference)
    service_url = _string_value(reference.get("service_url") or reference.get("serviceUrl"))
    conversation_id = _string_value(
        reference.get("conversation_id")
        or reference.get("conversationId")
        or candidate.teams_conversation_id
    )
    bot_id = _string_value(reference.get("bot_id") or reference.get("botId"))
    if not service_url or not conversation_id:
        return None
    return _ConversationTarget(
        service_url=service_url,
        conversation_id=conversation_id,
        bot_id=bot_id,
    )


def _normalize_conversation_reference(value: object) -> dict[str, object]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        if isinstance(parsed, dict):
            return parsed
    return {}


def _record_delivery_log(
    connection: Connection,
    *,
    candidate: _TeamsDeliveryCandidate,
    delivery_status: str,
    error_code: str | None,
    now: datetime,
) -> None:
    connection.execute(
        notification_logs.insert().values(
            id=str(uuid4()),
            notification_id=candidate.notification_id,
            delivery_status=delivery_status,
            dedupe_key=candidate.dedupe_key,
            delivery_attempt=_next_delivery_attempt(connection, candidate.notification_id),
            delivered_at=now if delivery_status == DELIVERY_STATUS_SENT else None,
            error_code=error_code,
            created_at=now,
        )
    )


def _next_delivery_attempt(connection: Connection, notification_id: str) -> int:
    current = connection.execute(
        select(func.max(notification_logs.c.delivery_attempt)).where(
            notification_logs.c.notification_id == notification_id
        )
    ).scalar_one()
    if current is None:
        return 1
    return int(current) + 1


def _string_value(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _normalize_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
