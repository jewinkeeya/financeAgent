from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal, Protocol, cast

from keeya_api.application.notification_deadline_reminder import (
    ReminderPointKey,
    build_deadline_reminder_dedupe_key,
    select_due_reminder_point,
)
from keeya_api.application.task_state_guard import assert_transition

ReminderKind = ReminderPointKey

EXPIRED_EVENT_TYPE: Final[str] = "expired"
# 中文说明：
# 该 reason 写入 `jobs.expired_reason` 和 audit reason_code，是用户动作超过
# deadline 后的稳定业务码。旧值 `task_deadline_exceeded` 语义过宽，容易被误解为
# worker 执行超时；新值明确限定为等待用户动作超时。
TASK_DEADLINE_EXPIRED_REASON: Final[str] = "user_action_deadline_exceeded"
REMINDER_AUDIT_ACTION: Final[str] = "task.deadline.reminder"
EXPIRED_AUDIT_ACTION: Final[str] = "task.deadline.expired"
NOTIFICATION_SKIP_AUDIT_ACTION: Final[str] = "task.deadline.notification_skipped"

PROMPT_MANIFEST_REFERENCES: Final[tuple[str, ...]] = (
    "prompt_manifest:task.deadline.reminder.24h",
    "prompt_manifest:task.deadline.reminder.2h",
    "prompt_manifest:task.deadline.expired",
)

# 兼容旧测试/调用方保留的符号常量。它们只作为内部审计引用，不得写入
# notification.summary；真正用户可见 summary 只能来自既有 notification 或
# jobs.latest_message。
TASK_DEADLINE_EXPIRED_PROMPT_REF: Final[str] = "prompt_manifest:task.deadline.expired"
TASK_DEADLINE_REMINDER_PROMPT_REF_BY_KIND: Final[dict[ReminderKind, str]] = {
    "24h": "prompt_manifest:task.deadline.reminder.24h",
    "2h": "prompt_manifest:task.deadline.reminder.2h",
}


@dataclass(frozen=True, slots=True)
class DeadlineNotificationRoute:
    """scheduler 复用既有消息路由的最小快照。

    中文说明：
    application 不生成用户可见文案，只消费 store 已按 company/job 隔离后解析的
    summary、接收人和渠道。没有可复用 summary 时下游必须 skip 用户通知并写 audit，
    不能用 prompt ref、job_type 或硬编码句子兜底。
    """

    recipient_id: str
    channel: str
    object_type: str
    object_id: str
    summary: str | None
    required_actor_role: str | None
    next_action: str | None
    deeplink_url: str | None
    message_version: int
    source_summary_ref: str | None


@dataclass(frozen=True, slots=True)
class DeadlineCandidate:
    """一轮 deadline scan 的任务快照。

    中文说明：
    该对象只携带 `jobs.deadline_at`，故意不暴露 `expire_at`，避免把任务整体
    过期时间误作本 scheduler 的时间源。真正更新时 infra 还会用 company/job/
    current_item/state/deadline/superseded 条件做 CAS。
    """

    job_id: str
    company_id: str
    job_type: str
    source_channel: str
    initiator_id: str
    required_actor_role: str | None
    required_actor_ref: str | None
    business_ref_type: str
    business_ref_id: str
    task_state: Literal["requires_user_action"]
    verification_status: str
    job_version: int
    deadline_at: datetime
    current_job_item_id: str | None
    route: DeadlineNotificationRoute


@dataclass(frozen=True, slots=True)
class DeadlineProcessResult:
    """deadline tick 的执行计数。

    中文说明：
    这些计数只描述 scheduler 是否完成状态/通知/审计动作，不代表 OCR、流水或
    任何财务业务结果可信。业务可信仍由各模块正式结果和 checker 决定。
    """

    scanned_jobs: int = 0
    reminder_notifications_sent: int = 0
    expired_jobs: int = 0
    notification_skips: int = 0
    audit_backfills: int = 0
    cas_misses: int = 0

    def plus(self, other: DeadlineProcessResult) -> DeadlineProcessResult:
        return DeadlineProcessResult(
            scanned_jobs=self.scanned_jobs + other.scanned_jobs,
            reminder_notifications_sent=(
                self.reminder_notifications_sent + other.reminder_notifications_sent
            ),
            expired_jobs=self.expired_jobs + other.expired_jobs,
            notification_skips=self.notification_skips + other.notification_skips,
            audit_backfills=self.audit_backfills + other.audit_backfills,
            cas_misses=self.cas_misses + other.cas_misses,
        )


@dataclass(frozen=True, slots=True)
class TaskDeadlineScanResult:
    """旧 scan API 的兼容返回结构。

    中文说明：
    当前 worker 测试仍引用 `process_task_deadline_scan` 的字段名；该结构只是对
    新 `DeadlineProcessResult` 的薄适配，不改变 deadline 行为边界。
    """

    scanned_count: int
    reminders_sent: int
    expired_count: int
    reconciled_count: int
    skipped_count: int


@dataclass(frozen=True, slots=True)
class DeadlineReminderWriteResult:
    """reminder 落库的事务结果。

    中文说明：
    notification 与 audit 必须在同一个 store 事务里完成或一起失败；application
    只根据结果计数，不在 notification 写完后再跨事务补 audit。
    """

    notification_sent: bool = False
    audit_backfilled: bool = False
    notification_skipped: bool = False


class TaskDeadlineStore(Protocol):
    """application 层依赖的持久化端口。

    中文说明：
    SQL、CAS、通知插入和 audit 写入全部限制在 infra 实现中；worker 只能调用
    application。这样可以统一状态机 guard，避免不同 runtime 私下改 jobs。
    """

    def scan_deadline_candidates(
        self,
        *,
        now: datetime,
        batch_size: int,
    ) -> list[DeadlineCandidate]: ...

    def load_sent_reminder_kinds(self, *, job_id: str) -> frozenset[ReminderKind]: ...

    def send_deadline_reminder(
        self,
        *,
        candidate: DeadlineCandidate,
        reminder_kind: ReminderKind,
        dedupe_key: str,
        now: datetime,
    ) -> DeadlineReminderWriteResult: ...

    def expire_deadline_job(self, *, candidate: DeadlineCandidate, now: datetime) -> bool: ...


def process_task_deadlines(
    *,
    now: datetime | None = None,
    batch_size: int = 100,
    store: TaskDeadlineStore | None = None,
) -> DeadlineProcessResult:
    """处理一轮 task deadline。

    中文说明：
    中文说明：
    本轮 merge-plan 将 scheduler 责任收窄到 `requires_user_action.deadline_at`。
    pending/running 的执行超时由各自 worker/recovery 语义处理，避免 deadline
    scheduler 在未等待人工动作时误把任务收敛为 expired。
    """

    effective_now = _normalize_datetime(now or datetime.now(UTC))
    effective_store = store or _default_store()
    candidates = effective_store.scan_deadline_candidates(
        now=effective_now,
        batch_size=batch_size,
    )
    result = DeadlineProcessResult(scanned_jobs=len(candidates))
    for candidate in candidates:
        result = result.plus(
            _process_candidate(store=effective_store, candidate=candidate, now=effective_now)
        )
    return result


def process_task_deadline_scan(
    *,
    now: datetime | None = None,
    limit: int | None = None,
) -> TaskDeadlineScanResult:
    """兼容旧 worker tick 的 scan 入口。

    中文说明：
    该函数不直接 import store，不写 SQL，只把旧 `limit` 参数映射到新服务的
    batch_size。保留它是为了不破坏既有 worker 测试和调用方命名。
    """

    result = process_task_deadlines(now=now, batch_size=limit or 100)
    return TaskDeadlineScanResult(
        scanned_count=result.scanned_jobs,
        reminders_sent=result.reminder_notifications_sent,
        expired_count=result.expired_jobs,
        reconciled_count=0,
        skipped_count=result.notification_skips + result.cas_misses,
    )


def sanitize_task_deadline_summary(
    *,
    latest_message: object,
    notification_summary: object,
    fallback_job_type: str,
) -> str:
    """选择可复用 summary，且过滤内部 prompt 引用。

    中文说明：
    summary 来源顺序遵循 merge-plan：jobs.latest_message、最新历史 notification、
    最后才是稳定的 job_type。所有 `prompt_manifest:*` 都会被过滤，不能进入
    notification.summary 或 Task Inbox display summary。
    """

    for candidate in (latest_message, notification_summary):
        text = _non_prompt_text(candidate)
        if text is not None:
            return text
    return fallback_job_type


def normalize_reminder_kinds(values: Iterable[str]) -> frozenset[ReminderKind]:
    normalized: set[ReminderKind] = set()
    for value in values:
        if value in {"24h", "2h"}:
            # 中文说明：
            # audit reason 是 JSON 文本，反序列化后只能得到普通 str。这里显式收窄到
            # ReminderKind，避免把未知字符串带回 reminder 选择逻辑。
            normalized.add(cast(ReminderKind, value))
    return frozenset(normalized)


def _process_candidate(
    *,
    store: TaskDeadlineStore,
    candidate: DeadlineCandidate,
    now: datetime,
) -> DeadlineProcessResult:
    deadline_at = _normalize_datetime(candidate.deadline_at)
    if deadline_at > now:
        return _process_due_reminder(store=store, candidate=candidate, now=now)
    return _process_deadline_expiration(store=store, candidate=candidate, now=now)


def _process_due_reminder(
    *,
    store: TaskDeadlineStore,
    candidate: DeadlineCandidate,
    now: datetime,
) -> DeadlineProcessResult:
    due_point = select_due_reminder_point(
        now=now,
        deadline_at=candidate.deadline_at,
        sent_points=store.load_sent_reminder_kinds(job_id=candidate.job_id),
    )
    if due_point is None:
        return DeadlineProcessResult()
    reminder_kind = due_point[0]
    dedupe_key = build_deadline_reminder_dedupe_key(
        job_id=candidate.job_id,
        recipient_id=candidate.route.recipient_id,
        channel=candidate.route.channel,
        message_version=candidate.route.message_version,
        reminder_point=reminder_kind,
    )
    write_result = store.send_deadline_reminder(
        candidate=candidate,
        reminder_kind=reminder_kind,
        dedupe_key=dedupe_key,
        now=now,
    )
    return DeadlineProcessResult(
        reminder_notifications_sent=1 if write_result.notification_sent else 0,
        audit_backfills=1 if write_result.audit_backfilled else 0,
        notification_skips=1 if write_result.notification_skipped else 0,
    )


def _process_deadline_expiration(
    *,
    store: TaskDeadlineStore,
    candidate: DeadlineCandidate,
    now: datetime,
) -> DeadlineProcessResult:
    assert_transition(candidate.task_state, "expired")
    if not store.expire_deadline_job(candidate=candidate, now=now):
        return DeadlineProcessResult(cas_misses=1)
    return DeadlineProcessResult(expired_jobs=1)


def _default_store() -> TaskDeadlineStore:
    from keeya_api.infra.task_deadline_store import SqlTaskDeadlineStore

    return SqlTaskDeadlineStore()


def _has_summary(value: str | None) -> bool:
    return value is not None and bool(value.strip())


def _non_prompt_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.startswith("prompt_manifest:"):
        return None
    return text


def _normalize_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
