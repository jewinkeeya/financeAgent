from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.job_recovery import (
    CheckResultStatus,
    JobCheckResultRecoveryInput,
    LatestJobCheckResult,
    TerminalMessageRecoveryDecision,
    build_terminal_message_dedupe_key,
    decide_job_check_result_recovery,
    terminal_event_type_for_check_status,
)
from keeya_api.application.task_state_guard import JobState
from keeya_api.infra.task_notification_store import (
    insert_task_notification,
    load_task_notification_by_dedupe_key,
    next_task_message_version,
)
from migrations.schema import job_check_results, jobs, notifications

TERMINAL_NOTIFICATION_EVENT_TYPES = ("completed", "completed_with_warning")
JOB_STATES = frozenset(
    {
        "pending",
        "queued",
        "running",
        "requires_user_action",
        "succeeded",
        "failed",
        "cancelled",
        "expired",
    }
)


@dataclass(frozen=True, slots=True)
class JobCheckResultPayload:
    check_result_id: str
    job_id: str
    checker_name: str
    status: str
    reason_code: str | None
    summary: str
    details: dict[str, Any] | None
    checked_version: int
    rule_version: str
    checked_at: datetime


@dataclass(frozen=True, slots=True)
class JobCheckResultRecoveryOutcome:
    job_id: str
    check_result_id: str | None
    verification_backfilled: bool
    recovered_verification_status: str | None
    terminal_message_decision: TerminalMessageRecoveryDecision
    terminal_notification_id: str | None
    terminal_dedupe_key: str | None


def record_job_check_result(
    connection: Connection,
    payload: JobCheckResultPayload,
) -> None:
    """Persist one deterministic checker result for a job version."""

    status = _normalize_check_status(payload.status)
    _assert_nonblank("checker_name", payload.checker_name)
    _assert_nonblank("summary", payload.summary)
    _assert_nonblank("rule_version", payload.rule_version)
    _assert_reason_code_matches_status(status, payload.reason_code)
    if payload.checked_version < 1:
        raise ValueError("checked_version must be >= 1")

    # checker result 是恢复可信度的正式事实源；这里直接写入结构化
    # payload，不尝试读取或修改业务结果表，避免把 checker 结论误升级为业务事实。
    connection.execute(
        job_check_results.insert().values(
            id=payload.check_result_id,
            job_id=payload.job_id,
            checker_name=payload.checker_name,
            status=status,
            reason_code=payload.reason_code,
            summary=payload.summary,
            details_json=payload.details,
            checked_version=payload.checked_version,
            rule_version=payload.rule_version,
            checked_at=payload.checked_at,
        )
    )


def record_current_version_job_check_result(
    connection: Connection,
    *,
    job_id: str,
    checker_name: str,
    status: str,
    reason_codes: Sequence[str] = (),
    summary: str,
    details: Mapping[str, Any] | None,
    rule_version: str,
    checked_at: datetime,
) -> str:
    """Persist a checker result for the job's current version.

    生产 runtime 只知道“当前任务刚刚完成 Checker 决策”，不应由
    各业务 store 手写 `checked_version`、`reason_code`、`check_result_id` 这些恢复
    关键字段。这里集中读取当前 job_version 并写入 `job_check_results`，保证 OCR、
    流水、分类/对账等路径使用同一套恢复事实源，同时不读取或修改业务结果。
    """

    job_row = _load_job_row(connection, job_id)
    normalized_status = _normalize_check_status(str(status))
    normalized_reason_codes = _normalize_reason_codes(reason_codes)
    reason_code = _primary_reason_code(
        status=normalized_status,
        checker_name=checker_name,
        reason_codes=normalized_reason_codes,
    )
    check_result_id = str(uuid4())
    record_job_check_result(
        connection,
        JobCheckResultPayload(
            check_result_id=check_result_id,
            job_id=job_id,
            checker_name=checker_name,
            status=normalized_status,
            reason_code=reason_code,
            summary=summary,
            details=_json_details(details),
            checked_version=int(job_row["job_version"]),
            rule_version=rule_version,
            checked_at=checked_at,
        ),
    )
    return check_result_id


def recover_job_from_latest_check_result(
    connection: Connection,
    *,
    job_id: str,
    now: datetime | None = None,
) -> JobCheckResultRecoveryOutcome:
    """Recover `jobs.verification_status` and terminal message from checker result.

    这是当前底座的唯一恢复入口。它只基于“当前 job_version 最新
    checker result”回填主任务验证状态；终态通知只补写旧 `notifications`
    兼容记录，不调用真实发送器，也不生成新的业务结果。
    """

    recovery_now = now or _utc_now()
    job_row = _load_job_row(connection, job_id)
    latest_check_result = _load_latest_current_check_result(connection, job_row=job_row)
    expected_event_type = (
        terminal_event_type_for_check_status(latest_check_result.status)
        if latest_check_result is not None
        else None
    )
    existing_terminal_notification = _load_existing_terminal_notification(
        connection,
        job_id=job_id,
        event_type=expected_event_type,
        recipient_id=str(job_row["initiator_id"]),
        channel=str(job_row["source_channel"]),
    )
    recovery_decision = decide_job_check_result_recovery(
        JobCheckResultRecoveryInput(
            job_id=job_id,
            job_version=int(job_row["job_version"]),
            task_state=_normalize_job_state(str(job_row["task_state"])),
            current_verification_status=str(job_row["verification_status"]),
            latest_check_result=latest_check_result,
            terminal_notification_exists=existing_terminal_notification is not None,
        )
    )

    if (
        recovery_decision.target_verification_status is not None
        and recovery_decision.verification_backfilled
    ):
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                verification_status=recovery_decision.target_verification_status,
                latest_message=recovery_decision.target_summary,
                updated_at=recovery_now,
            )
        )

    terminal_notification = _recover_terminal_notification(
        connection,
        job_row=job_row,
        latest_check_result=latest_check_result,
        existing_terminal_notification=existing_terminal_notification,
        decision=recovery_decision.terminal_message_decision,
        now=recovery_now,
    )

    return JobCheckResultRecoveryOutcome(
        job_id=job_id,
        check_result_id=recovery_decision.check_result_id,
        verification_backfilled=recovery_decision.verification_backfilled,
        recovered_verification_status=(
            recovery_decision.target_verification_status
            if recovery_decision.target_verification_status is not None
            else None
        ),
        terminal_message_decision=recovery_decision.terminal_message_decision,
        terminal_notification_id=(
            str(terminal_notification["id"]) if terminal_notification is not None else None
        ),
        terminal_dedupe_key=(
            str(terminal_notification["dedupe_key"])
            if terminal_notification is not None
            else None
        ),
    )


def _load_job_row(connection: Connection, job_id: str) -> RowMapping:
    return connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()


def _load_latest_current_check_result(
    connection: Connection,
    *,
    job_row: RowMapping,
) -> LatestJobCheckResult | None:
    row = (
        connection.execute(
            select(job_check_results)
            .where(
                job_check_results.c.job_id == job_row["id"],
                job_check_results.c.checked_version == int(job_row["job_version"]),
            )
            .order_by(
                job_check_results.c.checked_at.desc(),
                job_check_results.c.created_at.desc(),
                job_check_results.c.id.desc(),
            )
            .limit(1)
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    return LatestJobCheckResult(
        check_result_id=str(row["id"]),
        status=_normalize_check_status(str(row["status"])),
        summary=str(row["summary"]),
        checked_version=int(row["checked_version"]),
    )


def _load_existing_terminal_notification(
    connection: Connection,
    *,
    job_id: str,
    event_type: str | None,
    recipient_id: str,
    channel: str,
) -> RowMapping | None:
    if event_type is None:
        return None
    return (
        connection.execute(
            select(notifications)
            .where(
                notifications.c.job_id == job_id,
                notifications.c.event_type == event_type,
                notifications.c.recipient_id == recipient_id,
                notifications.c.channel == channel,
            )
            .order_by(notifications.c.message_version.desc(), notifications.c.created_at.desc())
            .limit(1)
        )
        .mappings()
        .one_or_none()
    )


def _recover_terminal_notification(
    connection: Connection,
    *,
    job_row: RowMapping,
    latest_check_result: LatestJobCheckResult | None,
    existing_terminal_notification: RowMapping | None,
    decision: TerminalMessageRecoveryDecision,
    now: datetime,
) -> RowMapping | None:
    if decision == "reuse_existing":
        return existing_terminal_notification
    if decision != "backfill_missing" or latest_check_result is None:
        return None

    # 终态消息恢复只补旧 `notifications` 兼容记录，并写一条
    # `delivery_status='recovered'` 的日志说明这是恢复补写，不代表系统重新发送。
    # 主消息、唯一键冲突和 log 顺序统一交给 task notification store 处理。
    event_type = terminal_event_type_for_check_status(latest_check_result.status)
    message_version = next_task_message_version(connection, str(job_row["id"]))
    dedupe_key = build_terminal_message_dedupe_key(
        job_id=str(job_row["id"]),
        event_type=event_type,
        recipient_id=str(job_row["initiator_id"]),
        channel=str(job_row["source_channel"]),
        message_version=message_version,
    )
    existing_by_dedupe_key = load_task_notification_by_dedupe_key(connection, dedupe_key)
    if existing_by_dedupe_key is not None:
        return existing_by_dedupe_key

    insert_task_notification(
        connection,
        job_id=str(job_row["id"]),
        company_id=str(job_row["company_id"]),
        recipient_id=str(job_row["initiator_id"]),
        channel=str(job_row["source_channel"]),
        event_type=event_type,
        job_type=str(job_row["job_type"]),
        task_state=str(job_row["task_state"]),
        object_type=str(job_row["business_ref_type"]),
        object_id=str(job_row["business_ref_id"]),
        summary=latest_check_result.summary,
        required_actor_role=None,
        next_action=None,
        deeplink_url=f"/tasks/{job_row['id']}",
        deadline_at=None,
        created_at=now,
        message_version=message_version,
        dedupe_key=dedupe_key,
        delivery_status="recovered",
        delivered_at=None,
        on_conflict="return_existing",
    )
    return load_task_notification_by_dedupe_key(connection, dedupe_key)


def _normalize_check_status(value: str) -> CheckResultStatus:
    if value not in {"PASS", "WARN", "FAIL"}:
        raise ValueError(f"unsupported checker status: {value}")
    return cast(CheckResultStatus, value)


def _normalize_reason_codes(reason_codes: Sequence[str]) -> tuple[str, ...]:
    normalized: list[str] = []
    for reason_code in reason_codes:
        text = str(reason_code).strip()
        if text == "" or text in normalized:
            continue
        normalized.append(text)
    return tuple(normalized)


def _primary_reason_code(
    *,
    status: CheckResultStatus,
    checker_name: str,
    reason_codes: tuple[str, ...],
) -> str | None:
    if status == "PASS":
        return None
    if reason_codes:
        return reason_codes[0]
    return f"{checker_name}.missing_reason_code"


def _json_details(details: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if details is None:
        return None
    # SQLAlchemy JSON 会原样持久化 tuple，但跨数据库读取形态可能不同。
    # 这里把顶层 tuple 规范成 list，避免恢复和测试在 SQLite/Postgres 间出现结构漂移。
    return {
        str(key): list(value) if isinstance(value, tuple) else value
        for key, value in details.items()
    }


def _normalize_job_state(value: str) -> JobState:
    # `JobState` 在当前仓库是 typing.Literal，不是运行时 Enum。
    # store 层仍要先做显式白名单校验，再 cast 给纯恢复决策函数，避免把脏数据
    # 透传成“类型正确”的状态。
    if value not in JOB_STATES:
        raise ValueError(f"unsupported job state: {value}")
    return cast(JobState, value)


def _assert_reason_code_matches_status(
    status: CheckResultStatus,
    reason_code: str | None,
) -> None:
    if status == "PASS":
        return
    if reason_code is None or reason_code.strip() == "":
        raise ValueError("reason_code is required for WARN/FAIL checker results")


def _assert_nonblank(field_name: str, value: str) -> None:
    # 数据库 `NOT NULL` 只能拦截缺值，拦不住空字符串。PRD 对
    # checker_name、summary、rule_version 都要求非空，因此 store 写入前
    # 先做非空白校验，避免恢复链路持久化不可解释的 checker 事实。
    if value.strip() == "":
        raise ValueError(f"{field_name} must be nonblank")


def _utc_now() -> datetime:
    return datetime.now(UTC)
