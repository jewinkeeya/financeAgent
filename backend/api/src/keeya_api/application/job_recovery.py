from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from keeya_api.application.task_state_guard import JobState, assert_transition

RecoveryDecision = Literal[
    "resume_running",
    "requeue_keep_identity",
    "converge_succeeded",
    "leave_as_is",
]
CheckResultStatus = Literal["PASS", "WARN", "FAIL"]
TerminalMessageRecoveryDecision = Literal[
    "backfill_missing",
    "reuse_existing",
    "skip_not_terminal",
    "skip_no_current_check_result",
]


@dataclass(frozen=True, slots=True)
class LatestJobCheckResult:
    check_result_id: str
    status: CheckResultStatus
    summary: str
    checked_version: int


@dataclass(frozen=True, slots=True)
class JobCheckResultRecoveryInput:
    job_id: str
    job_version: int
    task_state: JobState
    current_verification_status: str
    latest_check_result: LatestJobCheckResult | None
    terminal_notification_exists: bool


@dataclass(frozen=True, slots=True)
class JobCheckResultRecoveryDecision:
    check_result_id: str | None
    target_verification_status: CheckResultStatus | None
    target_summary: str | None
    verification_backfilled: bool
    terminal_message_decision: TerminalMessageRecoveryDecision
    note: str


@dataclass(frozen=True, slots=True)
class JobRecoveryInput:
    job_id: str
    job_version: int
    dedupe_key: str
    state: JobState
    lease_expires_at: datetime | None
    heartbeat_at: datetime | None
    business_result_written: bool
    user_action_materialized: bool = False
    blocked_item_is_current: bool = False
    max_lease_age: timedelta = timedelta(minutes=5)


@dataclass(frozen=True, slots=True)
class JobRecoveryOutcome:
    decision: RecoveryDecision
    new_state: JobState | None
    kept_job_id: str
    kept_job_version: int
    kept_dedupe_key: str
    note: str


def recover_job(job_input: JobRecoveryInput, *, now: datetime) -> JobRecoveryOutcome:
    if job_input.state == "running":
        return _recover_running_job(job_input, now=now)
    if job_input.state == "queued":
        return _recover_queued_job(job_input)
    if job_input.state == "requires_user_action":
        return _recover_requires_user_action_job(job_input)
    return _leave_job_as_is(job_input)


def decide_job_check_result_recovery(
    recovery_input: JobCheckResultRecoveryInput,
) -> JobCheckResultRecoveryDecision:
    """决定 checker 结果是否能驱动任务验证状态与终态消息恢复。

    这里故意保持纯函数，不读取数据库、不发送消息。infra store 负责
    选择“当前 job_version 最新 checker result”和写回 SQL；本函数只判断这些
    输入是否足以形成可信恢复动作，避免把通知持久化状态误当作验证事实。
    """

    latest_check_result = recovery_input.latest_check_result
    if latest_check_result is None:
        return JobCheckResultRecoveryDecision(
            check_result_id=None,
            target_verification_status=None,
            target_summary=None,
            verification_backfilled=False,
            terminal_message_decision="skip_no_current_check_result",
            note="no checker result exists for the current job version",
        )

    if latest_check_result.checked_version != recovery_input.job_version:
        return JobCheckResultRecoveryDecision(
            check_result_id=None,
            target_verification_status=None,
            target_summary=None,
            verification_backfilled=False,
            terminal_message_decision="skip_no_current_check_result",
            note="latest checker result does not match current job_version",
        )

    verification_backfilled = (
        recovery_input.current_verification_status != latest_check_result.status
    )
    if recovery_input.task_state != "succeeded":
        terminal_message_decision: TerminalMessageRecoveryDecision = "skip_not_terminal"
    elif recovery_input.terminal_notification_exists:
        terminal_message_decision = "reuse_existing"
    else:
        terminal_message_decision = "backfill_missing"

    return JobCheckResultRecoveryDecision(
        check_result_id=latest_check_result.check_result_id,
        target_verification_status=latest_check_result.status,
        target_summary=latest_check_result.summary,
        verification_backfilled=verification_backfilled,
        terminal_message_decision=terminal_message_decision,
        note="checker result can recover verification status for current job version",
    )


def terminal_event_type_for_check_status(status: CheckResultStatus) -> str:
    # 沿用当前任务系统的终态消息兼容口径：
    # WARN 需要独立事件以便 UI/审计识别风险完成；PASS/FAIL 都是 checker 完成后的
    # 终态通知，其中 FAIL 的不可交付性由 `verification_status` 和 summary 表达，
    # 不能把它误写成业务执行失败。
    if status == "WARN":
        return "completed_with_warning"
    return "completed"


def build_terminal_message_dedupe_key(
    *,
    job_id: str,
    event_type: str,
    recipient_id: str,
    channel: str,
    message_version: int,
) -> str:
    # PRD 4.9 规定 job_message 的 dedupe 由任务、事件、接收人、渠道
    # 和消息版本五元组组成。旧表兼容层必须复用同一五元组，不能通过提高版本号
    # 来绕过已有终态消息。
    return f"{job_id}:{event_type}:{recipient_id}:{channel}:{message_version}"


def _recover_running_job(
    job_input: JobRecoveryInput,
    *,
    now: datetime,
) -> JobRecoveryOutcome:
    heartbeat_note = _heartbeat_note(job_input, now=now)
    if job_input.business_result_written:
        return _build_outcome(
            job_input,
            decision="converge_succeeded",
            new_state="succeeded",
            note=(
                "final business result already persisted while job stayed non-terminal; "
                f"converge to succeeded with the original identity{heartbeat_note}"
            ),
        )

    lease_expires_at = job_input.lease_expires_at
    if lease_expires_at is None or lease_expires_at > now:
        return _build_outcome(
            job_input,
            decision="resume_running",
            new_state="running",
            note=f"running lease still active; resume existing execution{heartbeat_note}",
        )

    return _build_outcome(
        job_input,
        decision="requeue_keep_identity",
        new_state="queued",
        note=f"lease expired before result commit; requeue with original identity{heartbeat_note}",
    )


def _recover_queued_job(job_input: JobRecoveryInput) -> JobRecoveryOutcome:
    if job_input.business_result_written:
        return _build_outcome(
            job_input,
            decision="converge_succeeded",
            new_state="succeeded",
            note=(
                "final business result already persisted while job remained queued; "
                "converge to succeeded"
            ),
        )

    return _build_outcome(
        job_input,
        decision="requeue_keep_identity",
        new_state="queued",
        note="queued job should be re-enqueued with the original identity",
    )


def _recover_requires_user_action_job(job_input: JobRecoveryInput) -> JobRecoveryOutcome:
    if job_input.user_action_materialized and job_input.blocked_item_is_current:
        return _build_outcome(
            job_input,
            decision="requeue_keep_identity",
            new_state="queued",
            note=(
                "required user input already materialized for the current blocker; "
                "requeue with the original identity"
            ),
        )

    return _leave_job_as_is(job_input)


def _leave_job_as_is(job_input: JobRecoveryInput) -> JobRecoveryOutcome:
    return _build_outcome(
        job_input,
        decision="leave_as_is",
        new_state=job_input.state,
        note=f"state {job_input.state!r} remains unchanged during restart recovery",
    )


def _build_outcome(
    job_input: JobRecoveryInput,
    *,
    decision: RecoveryDecision,
    new_state: JobState | None,
    note: str,
) -> JobRecoveryOutcome:
    if new_state is not None:
        assert_transition(job_input.state, new_state)

    return JobRecoveryOutcome(
        decision=decision,
        new_state=new_state,
        kept_job_id=job_input.job_id,
        kept_job_version=job_input.job_version,
        kept_dedupe_key=job_input.dedupe_key,
        note=note,
    )


def _heartbeat_note(job_input: JobRecoveryInput, *, now: datetime) -> str:
    if job_input.heartbeat_at is None:
        return ""

    heartbeat_age = now - job_input.heartbeat_at
    if heartbeat_age > job_input.max_lease_age:
        return (
            "; last heartbeat is stale "
            f"({heartbeat_age} > {job_input.max_lease_age})"
        )
    return (
        "; last heartbeat age="
        f"{heartbeat_age} within max_lease_age={job_input.max_lease_age}"
    )
