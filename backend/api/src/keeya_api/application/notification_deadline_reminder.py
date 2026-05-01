from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Literal

ReminderPointKey = Literal["24h", "2h"]
ScheduledReminderPoint = tuple[ReminderPointKey, datetime]

DEADLINE_REMINDER_EVENT_TYPE: Final[str] = "deadline_reminder"


@dataclass(frozen=True, slots=True)
class ReminderPoint:
    key: ReminderPointKey
    offset: timedelta


# PRD 把截止提醒固定为 `24h / 2h` 两档，且 merge-plan 明确要求
# reminder 使用单一稳定 `event_type='deadline_reminder'`。因此这里把“点位”
# 建模成稳定的内部 key，而不是再向外扩展新的事件类型，避免扩大既有查询/
# 断言面的冲击，同时让 dedupe_key 可以稳定表达
# `job_id + message_version + reminder_point`。
REMINDER_POINTS: Final[tuple[ReminderPoint, ...]] = (
    ReminderPoint(key="24h", offset=timedelta(hours=24)),
    ReminderPoint(key="2h", offset=timedelta(hours=2)),
)
_REMINDER_POINT_KEYS: Final[frozenset[ReminderPointKey]] = frozenset(
    point.key for point in REMINDER_POINTS
)


def compute_reminder_schedule(deadline_at: datetime) -> tuple[ScheduledReminderPoint, ...]:
    return tuple(
        (point.key, deadline_at - point.offset)
        for point in REMINDER_POINTS
    )


def build_deadline_reminder_dedupe_key(
    *,
    job_id: str,
    recipient_id: str,
    channel: str,
    message_version: int,
    reminder_point: ReminderPointKey,
) -> str:
    # deadline reminder 的唯一性不能只靠 `job_id + message_version + point`，
    # 还必须继承 PRD 里 notification dedupe 的接收人/渠道维度。否则同一 job 在
    # 不同接收人或不同 channel 之间切换时，旧提醒可能错误压制新路由的提醒。
    return (
        f"{job_id}:{DEADLINE_REMINDER_EVENT_TYPE}:{message_version}:"
        f"{recipient_id}:{channel}:{reminder_point}"
    )


def extract_sent_reminder_points(
    *,
    job_id: str,
    recipient_id: str,
    channel: str,
    message_version: int,
    dedupe_keys: Iterable[str],
) -> frozenset[ReminderPointKey]:
    # reminder 的幂等边界必须锚定“当前活跃轮次”，不能只按 `job_id`
    # 聚合，否则旧 deadline 轮次留下的 reminder 会错误压制新 `message_version`
    # 的提醒。由于 dedupe_key 还把 `recipient_id + channel` 纳入了路由维度，
    # sent-point 识别也必须按同一路由收口，避免旧路由已发出的 reminder
    # 错误压制新路由的同一点位。
    prefix = (
        f"{job_id}:{DEADLINE_REMINDER_EVENT_TYPE}:{message_version}:"
        f"{recipient_id}:{channel}:"
    )
    sent_points: set[ReminderPointKey] = set()
    for dedupe_key in dedupe_keys:
        if not dedupe_key.startswith(prefix):
            continue
        _route_prefix, _separator, reminder_point = dedupe_key[len(prefix) :].rpartition(":")
        if reminder_point in _REMINDER_POINT_KEYS:
            sent_points.add(reminder_point)
    return frozenset(sent_points)


def select_due_reminder_point(
    *,
    now: datetime,
    deadline_at: datetime,
    sent_points: Iterable[ReminderPointKey | str],
) -> ScheduledReminderPoint | None:
    normalized_now = _normalize_utc_datetime(now)
    normalized_deadline = _normalize_utc_datetime(deadline_at)

    # 截止后不再发送 reminder；过了 deadline 仍停留在
    # `requires_user_action` 的任务，应由状态收敛逻辑把它视为 expired，而不是继续补发。
    if normalized_now >= normalized_deadline:
        return None

    normalized_sent_points = frozenset(
        point for point in sent_points if point in _REMINDER_POINT_KEYS
    )
    sent_indices = [
        index
        for index, point in enumerate(REMINDER_POINTS)
        if point.key in normalized_sent_points
    ]
    latest_sent_index = max(sent_indices, default=-1)
    due_points = [
        schedule
        for index, schedule in enumerate(compute_reminder_schedule(normalized_deadline))
        if index > latest_sent_index
        and schedule[1] <= normalized_now
        and schedule[0] not in normalized_sent_points
    ]
    if not due_points:
        return None

    # merge-plan 明确要求 overdue 只补发“最晚未发送点”。worker 若
    # 错过多个 tick，只能补发离当前 deadline 最近的一档，避免用户在同一次
    # 扫描里收到 24h 和 2h 两条历史 reminder，破坏通知节奏和幂等口径。
    # 同时，一旦更晚的点位（例如 2h）已经发出，更早的点位（例如 24h）就必须
    # 永久失效，不能在后续 tick 里反向补发出“更老的提醒”。
    return due_points[-1]


def _normalize_utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
