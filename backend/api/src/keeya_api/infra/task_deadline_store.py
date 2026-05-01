from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import exists, select, update
from sqlalchemy.exc import IntegrityError

from keeya_api.application.task_deadline import (
    EXPIRED_AUDIT_ACTION,
    EXPIRED_EVENT_TYPE,
    NOTIFICATION_SKIP_AUDIT_ACTION,
    PROMPT_MANIFEST_REFERENCES,
    REMINDER_AUDIT_ACTION,
    TASK_DEADLINE_EXPIRED_PROMPT_REF,
    TASK_DEADLINE_EXPIRED_REASON,
    TASK_DEADLINE_REMINDER_PROMPT_REF_BY_KIND,
    DeadlineCandidate,
    DeadlineNotificationRoute,
    DeadlineReminderWriteResult,
    ReminderKind,
    TaskDeadlineScanResult,
    normalize_reminder_kinds,
    sanitize_task_deadline_summary,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.task_notification_store import (
    build_task_notification_dedupe_key,
    insert_task_notification,
    latest_task_message_version,
)
from migrations.schema import (  # type: ignore[import-untyped]
    audit_logs,
    job_items,
    jobs,
    notifications,
    work_items,
)


class SqlTaskDeadlineStore:
    """deadline scheduler 的唯一 SQL 持久化边界。

    中文说明：
    worker 不 import 本类；application 通过 Protocol 调用。本类所有更新均带
    company/job/current item 范围，过期收敛会校验 current state、deadline 和
    superseded，避免覆盖并发 worker 的终态写入。
    """

    def scan_deadline_candidates(
        self,
        *,
        now: datetime,
        batch_size: int,
    ) -> list[DeadlineCandidate]:
        scan_until = _normalize_datetime(now) + timedelta(hours=24)
        with get_engine().begin() as connection:
            deadline_guard = _deadline_for_dialect(connection.dialect.name, scan_until)
            rows = (
                connection.execute(
                    select(jobs)
                    .where(
                        jobs.c.task_state == "requires_user_action",
                        jobs.c.deadline_at.is_not(None),
                        jobs.c.deadline_at <= deadline_guard,
                        jobs.c.superseded_by_job_id.is_(None),
                        # 中文注释：deadline reminder 只面向仍有待处理人工动作的任务。
                        # OCR confirm/mark_invalid 已消费 action token 后会关闭 work_item；
                        # 即使 job 行因历史数据仍停在 requires_user_action，也不能再发提醒。
                        exists(
                            select(work_items.c.id).where(
                                work_items.c.company_id == jobs.c.company_id,
                                work_items.c.job_id == jobs.c.id,
                                work_items.c.closed_at.is_(None),
                            )
                        ),
                    )
                    .order_by(jobs.c.deadline_at.asc(), jobs.c.created_at.asc())
                    .limit(batch_size)
                )
                .mappings()
                .all()
            )
            return [_row_to_candidate(row, route=self._load_route(connection, row)) for row in rows]

    def load_sent_reminder_kinds(self, *, job_id: str) -> frozenset[ReminderKind]:
        with get_engine().begin() as connection:
            reasons = (
                connection.execute(
                    select(audit_logs.c.reason).where(
                        audit_logs.c.job_id == job_id,
                        audit_logs.c.action == REMINDER_AUDIT_ACTION,
                    )
                )
                .scalars()
                .all()
            )
        kinds: list[str] = []
        for raw_reason in reasons:
            try:
                payload = json.loads(str(raw_reason))
            except json.JSONDecodeError:
                continue
            reminder_kind = payload.get("reminder_kind")
            if isinstance(reminder_kind, str):
                kinds.append(reminder_kind)
        return normalize_reminder_kinds(kinds)

    def send_deadline_reminder(
        self,
        *,
        candidate: DeadlineCandidate,
        reminder_kind: ReminderKind,
        dedupe_key: str,
        now: datetime,
    ) -> DeadlineReminderWriteResult:
        with get_engine().begin() as connection:
            if not _reminder_candidate_still_active(connection, candidate=candidate, now=now):
                return DeadlineReminderWriteResult()

            if _audit_exists(
                connection,
                audit_id=_audit_id(
                    company_id=candidate.company_id,
                    job_id=candidate.job_id,
                    action=REMINDER_AUDIT_ACTION,
                    event_type="deadline_reminder",
                    reminder_kind=reminder_kind,
                ),
            ):
                return DeadlineReminderWriteResult()

            if candidate.route.summary is None:
                _insert_audit_record(
                    connection,
                    candidate=candidate,
                    action=NOTIFICATION_SKIP_AUDIT_ACTION,
                    event_type="deadline_reminder",
                    reminder_kind=reminder_kind,
                    source_summary_ref=None,
                    now=now,
                )
                return DeadlineReminderWriteResult(notification_skipped=True)

            existing_notification = _notification_exists(connection, dedupe_key=dedupe_key)
            if existing_notification:
                audit_inserted = _insert_audit_record(
                    connection,
                    candidate=candidate,
                    action=REMINDER_AUDIT_ACTION,
                    event_type="deadline_reminder",
                    reminder_kind=reminder_kind,
                    source_summary_ref=candidate.route.source_summary_ref,
                    now=now,
                    backfilled=True,
                )
                return DeadlineReminderWriteResult(audit_backfilled=audit_inserted)

            inserted = _insert_deadline_reminder_notification(
                connection,
                candidate=candidate,
                dedupe_key=dedupe_key,
                now=now,
            )
            if inserted is None and _notification_exists(connection, dedupe_key=dedupe_key):
                audit_inserted = _insert_audit_record(
                    connection,
                    candidate=candidate,
                    action=REMINDER_AUDIT_ACTION,
                    event_type="deadline_reminder",
                    reminder_kind=reminder_kind,
                    source_summary_ref=candidate.route.source_summary_ref,
                    now=now,
                    backfilled=True,
                )
                return DeadlineReminderWriteResult(audit_backfilled=audit_inserted)
            if inserted is None:
                return DeadlineReminderWriteResult(notification_skipped=True)

            _insert_audit_record(
                connection,
                candidate=candidate,
                action=REMINDER_AUDIT_ACTION,
                event_type="deadline_reminder",
                reminder_kind=reminder_kind,
                source_summary_ref=candidate.route.source_summary_ref,
                now=now,
            )
            return DeadlineReminderWriteResult(notification_sent=True)

    def expire_deadline_job(self, *, candidate: DeadlineCandidate, now: datetime) -> bool:
        with get_engine().begin() as connection:
            deadline_guard = _deadline_for_dialect(connection.dialect.name, candidate.deadline_at)
            current_item_guard = (
                jobs.c.current_job_item_id.is_(None)
                if candidate.current_job_item_id is None
                else jobs.c.current_job_item_id == candidate.current_job_item_id
            )
            result = connection.execute(
                update(jobs)
                .where(
                    jobs.c.company_id == candidate.company_id,
                    jobs.c.id == candidate.job_id,
                    current_item_guard,
                    jobs.c.task_state == candidate.task_state,
                    jobs.c.task_state == "requires_user_action",
                    jobs.c.deadline_at == deadline_guard,
                    jobs.c.superseded_by_job_id.is_(None),
                )
                .values(
                    task_state="expired",
                    expired_reason=TASK_DEADLINE_EXPIRED_REASON,
                    required_actor_role=None,
                    required_actor_ref=None,
                    deadline_at=None,
                    finished_at=now,
                    updated_at=now,
                )
            )
            if result.rowcount != 1:
                return False

            if candidate.current_job_item_id is not None:
                # 中文说明：
                # 只释放当前 item 的 token/lease/heartbeat，避免批量改写历史步骤；
                # 这能让旧动作卡片失效，同时不破坏已完成 item 的审计链。
                connection.execute(
                    update(job_items)
                    .where(
                        job_items.c.id == candidate.current_job_item_id,
                        job_items.c.job_id == candidate.job_id,
                        ~job_items.c.task_state.in_(
                            ("succeeded", "failed", "cancelled", "expired")
                        ),
                    )
                    .values(
                        task_state="expired",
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
            connection.execute(
                update(work_items)
                .where(
                    work_items.c.company_id == candidate.company_id,
                    work_items.c.job_id == candidate.job_id,
                    work_items.c.closed_at.is_(None),
                )
                .values(closed_at=now, updated_at=now)
            )
            if _insert_expired_notification(connection, candidate=candidate, now=now):
                _insert_audit_record(
                    connection,
                    candidate=candidate,
                    action=EXPIRED_AUDIT_ACTION,
                    event_type=EXPIRED_EVENT_TYPE,
                    reminder_kind=None,
                    source_summary_ref=candidate.route.source_summary_ref,
                    now=now,
                )
            else:
                _insert_audit_record(
                    connection,
                    candidate=candidate,
                    action=NOTIFICATION_SKIP_AUDIT_ACTION,
                    event_type=EXPIRED_EVENT_TYPE,
                    reminder_kind=None,
                    source_summary_ref=None,
                    now=now,
                )
            return True

    def _load_route(self, connection, row) -> DeadlineNotificationRoute:
        notification_row = (
            connection.execute(
                select(notifications)
                .where(
                    notifications.c.company_id == row["company_id"],
                    notifications.c.job_id == row["id"],
                )
                .order_by(notifications.c.message_version.desc(), notifications.c.created_at.desc())
            )
            .mappings()
            .first()
        )
        summary, source_summary_ref = _summary_with_ref(row, notification_row)
        if notification_row is not None:
            return DeadlineNotificationRoute(
                recipient_id=str(notification_row["recipient_id"]),
                channel=str(notification_row["channel"]),
                object_type=str(notification_row["object_type"]),
                object_id=str(notification_row["object_id"]),
                summary=summary,
                required_actor_role=_optional_text(notification_row["required_actor_role"]),
                next_action=_optional_text(notification_row["next_action"]),
                deeplink_url=_optional_text(notification_row["deeplink_url"]),
                message_version=int(notification_row["message_version"]),
                source_summary_ref=source_summary_ref,
            )

        return DeadlineNotificationRoute(
            recipient_id=str(row["required_actor_ref"] or row["initiator_id"]),
            channel=str(row["source_channel"]),
            object_type=str(row["business_ref_type"]),
            object_id=str(row["business_ref_id"]),
            summary=summary,
            required_actor_role=_optional_text(row["required_actor_role"]),
            next_action=None,
            deeplink_url=None,
            message_version=latest_task_message_version(connection, str(row["id"])),
            source_summary_ref=source_summary_ref,
        )


def _insert_deadline_reminder_notification(
    connection,
    *,
    candidate: DeadlineCandidate,
    dedupe_key: str,
    now: datetime,
):
    if candidate.route.summary is None:
        return None
    return insert_task_notification(
        connection,
        job_id=candidate.job_id,
        company_id=candidate.company_id,
        recipient_id=candidate.route.recipient_id,
        channel=candidate.route.channel,
        event_type="deadline_reminder",
        job_type=candidate.job_type,
        task_state=candidate.task_state,
        object_type=candidate.route.object_type,
        object_id=candidate.route.object_id,
        summary=candidate.route.summary,
        required_actor_role=candidate.route.required_actor_role,
        next_action=candidate.route.next_action,
        deeplink_url=candidate.route.deeplink_url,
        deadline_at=candidate.deadline_at,
        created_at=now,
        message_version=candidate.route.message_version,
        dedupe_key=dedupe_key,
        on_conflict="return_none",
    )


def _reminder_candidate_still_active(
    connection,
    *,
    candidate: DeadlineCandidate,
    now: datetime,
) -> bool:
    deadline_guard = _deadline_for_dialect(connection.dialect.name, candidate.deadline_at)
    now_guard = _deadline_for_dialect(connection.dialect.name, now)
    current_item_guard = (
        jobs.c.current_job_item_id.is_(None)
        if candidate.current_job_item_id is None
        else jobs.c.current_job_item_id == candidate.current_job_item_id
    )
    # 中文说明：
    # reminder 不能只相信 scan 快照。发送前重新校验 job 仍是同一轮 active
    # deadline，否则终态/替换轮次可能收到过期动作提醒。
    row = connection.execute(
        select(jobs.c.id).where(
            jobs.c.company_id == candidate.company_id,
            jobs.c.id == candidate.job_id,
            jobs.c.job_version == candidate.job_version,
            current_item_guard,
            jobs.c.task_state == candidate.task_state,
            jobs.c.task_state == "requires_user_action",
            jobs.c.deadline_at == deadline_guard,
            jobs.c.deadline_at > now_guard,
            jobs.c.superseded_by_job_id.is_(None),
        )
    ).first()
    return row is not None


def _insert_expired_notification(
    connection,
    *,
    candidate: DeadlineCandidate,
    now: datetime,
) -> bool:
    if candidate.route.summary is None:
        return False
    message_version = latest_task_message_version(connection, candidate.job_id) + 1
    dedupe_key = build_task_notification_dedupe_key(
        job_id=candidate.job_id,
        event_type=EXPIRED_EVENT_TYPE,
        recipient_id=candidate.route.recipient_id,
        channel=candidate.route.channel,
        message_version=message_version,
    )
    inserted = insert_task_notification(
        connection,
        job_id=candidate.job_id,
        company_id=candidate.company_id,
        recipient_id=candidate.route.recipient_id,
        channel=candidate.route.channel,
        event_type=EXPIRED_EVENT_TYPE,
        job_type=candidate.job_type,
        task_state="expired",
        object_type=candidate.route.object_type,
        object_id=candidate.route.object_id,
        summary=candidate.route.summary,
        required_actor_role=None,
        next_action=None,
        deeplink_url=candidate.route.deeplink_url,
        deadline_at=None,
        created_at=now,
        message_version=message_version,
        dedupe_key=dedupe_key,
        on_conflict="return_existing",
    )
    return inserted is not None


def _insert_audit_record(
    connection,
    *,
    candidate: DeadlineCandidate,
    action: str,
    event_type: str,
    reminder_kind: ReminderKind | None,
    source_summary_ref: str | None,
    now: datetime,
    backfilled: bool = False,
) -> bool:
    audit_id = _audit_id(
        company_id=candidate.company_id,
        job_id=candidate.job_id,
        action=action,
        event_type=event_type,
        reminder_kind=reminder_kind,
    )
    if _audit_exists(connection, audit_id=audit_id):
        return False
    try:
        with connection.begin_nested():
            connection.execute(
                audit_logs.insert().values(
                    id=audit_id,
                    company_id=candidate.company_id,
                    actor_id="system:task_deadline_scheduler",
                    actor_role="system",
                    action=action,
                    object_type="job",
                    object_id=candidate.job_id,
                    request_source="scheduler",
                    job_id=candidate.job_id,
                    reason=_audit_reason(
                        event_type=event_type,
                        reminder_kind=reminder_kind,
                        deadline_at=candidate.deadline_at,
                        source_summary_ref=source_summary_ref,
                        backfilled=backfilled,
                    ),
                    created_at=now,
                )
            )
    except IntegrityError:
        return False
    return True


def _audit_exists(connection, *, audit_id: str) -> bool:
    return (
        connection.execute(select(audit_logs.c.id).where(audit_logs.c.id == audit_id))
        .scalars()
        .first()
        is not None
    )


def _notification_exists(connection, *, dedupe_key: str) -> bool:
    return (
        connection.execute(
            select(notifications.c.id).where(notifications.c.dedupe_key == dedupe_key)
        )
        .scalars()
        .first()
        is not None
    )


def _summary_with_ref(row, notification_row) -> tuple[str, str]:
    latest_message = _optional_text(row["latest_message"])
    notification_summary = (
        _optional_text(notification_row["summary"]) if notification_row is not None else None
    )
    summary = sanitize_task_deadline_summary(
        latest_message=latest_message,
        notification_summary=notification_summary,
        fallback_job_type=str(row["job_type"]),
    )
    if _non_prompt_text(latest_message) is not None:
        return summary, "jobs.latest_message"
    if notification_row is not None and _non_prompt_text(notification_summary) is not None:
        return summary, f"notification:{notification_row['id']}"
    return summary, "jobs.job_type"


def run_task_deadline_scan(
    *,
    now: datetime,
    limit: int | None = None,
) -> TaskDeadlineScanResult:
    # 兼容旧 infra 入口；真正编排仍回到 application，避免双写两套规则。
    from keeya_api.application.task_deadline import process_task_deadline_scan

    return process_task_deadline_scan(now=now, limit=limit)


def _row_to_candidate(row, *, route: DeadlineNotificationRoute) -> DeadlineCandidate:
    deadline_at = row["deadline_at"]
    if not isinstance(deadline_at, datetime):
        raise TypeError("deadline_at must be datetime")
    return DeadlineCandidate(
        job_id=str(row["id"]),
        company_id=str(row["company_id"]),
        job_type=str(row["job_type"]),
        source_channel=str(row["source_channel"]),
        initiator_id=str(row["initiator_id"]),
        required_actor_role=_optional_text(row["required_actor_role"]),
        required_actor_ref=_optional_text(row["required_actor_ref"]),
        business_ref_type=str(row["business_ref_type"]),
        business_ref_id=str(row["business_ref_id"]),
        task_state=str(row["task_state"]),  # type: ignore[arg-type]
        verification_status=str(row["verification_status"]),
        job_version=int(row["job_version"]),
        deadline_at=_normalize_datetime(deadline_at),
        current_job_item_id=_optional_text(row["current_job_item_id"]),
        route=route,
    )


def _audit_id(
    *,
    company_id: str,
    job_id: str,
    action: str,
    event_type: str,
    reminder_kind: ReminderKind | None,
) -> str:
    key = f"keeya:task-deadline:{company_id}:{job_id}:{action}:{event_type}:{reminder_kind}"
    return str(uuid5(NAMESPACE_URL, key))


def _audit_reason(
    *,
    event_type: str,
    reminder_kind: ReminderKind | None,
    deadline_at: datetime,
    source_summary_ref: str | None,
    backfilled: bool,
) -> str:
    prompt_ref = (
        TASK_DEADLINE_REMINDER_PROMPT_REF_BY_KIND[reminder_kind]
        if reminder_kind is not None
        else TASK_DEADLINE_EXPIRED_PROMPT_REF
    )
    payload = {
        "event_type": event_type,
        "reminder_kind": reminder_kind,
        "deadline_field": "deadline_at",
        "reason_code": _reason_code(event_type=event_type, reminder_kind=reminder_kind),
        "deadline_at": _format_datetime(deadline_at),
        "prompt_ref": prompt_ref,
        "prompt_manifest_references": list(PROMPT_MANIFEST_REFERENCES),
        "source_summary_ref": source_summary_ref,
        "backfilled": backfilled,
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _reason_code(*, event_type: str, reminder_kind: ReminderKind | None) -> str:
    if event_type == "deadline_reminder" and reminder_kind is not None:
        return f"task_deadline_reminder_{reminder_kind}_due"
    if event_type == EXPIRED_EVENT_TYPE:
        return TASK_DEADLINE_EXPIRED_REASON
    return "task_deadline_notification_event"


def _deadline_for_dialect(dialect_name: str, value: datetime) -> datetime:
    normalized = _normalize_datetime(value)
    if dialect_name == "sqlite":
        return normalized.replace(tzinfo=None)
    return normalized


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text else None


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


def _format_datetime(value: datetime) -> str:
    return _normalize_datetime(value).isoformat(timespec="seconds").replace("+00:00", "Z")
