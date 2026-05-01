from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import perf_counter
from typing import Literal, TypeAlias, TypedDict

from sqlalchemy import func, or_, select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.infra.batch_attachment_store import (
    BATCH_ATTACHMENT_JOB_TYPE,
    OCR_RESULT_FAILED_ERROR_CODE,
    BatchAttachmentContext,
    BatchAttachmentManifestItem,
    OcrJobSnapshot,
    get_batch_context,
    load_ocr_job_snapshot,
    sync_batch_context_state,
)
from keeya_api.infra.batch_attachment_task.recovery import (
    resolve_batch_attachment_recovery_branch,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.task_notification_store import insert_task_notification
from keeya_api.infra.telemetry import build_batch_ocr_telemetry_events
from keeya_domain import TaskState, VerificationStatus
from migrations.schema import job_items, jobs

logger = logging.getLogger(__name__)

BATCH_ATTACHMENT_LEASE_SECONDS = 60
_MANUAL_REVIEW_ACTION = "manual_batch_attachment_review"
_RETRY_FAILURE_REASON = "all_batch_attachment_items_failed"
_RETRY_EXHAUSTED_REASON = "all_batch_attachment_items_failed_after_retries"
_PARTIAL_TIMEOUT_REASON = "batch_partial_processed_timeout"
_RECOVERY_RETRY_EXHAUSTED_REASON = "lease_expired_retry_exhausted"
_LOCK_OWNER_PREFIX = "batch_attachment_process"
_SUMMARY_MESSAGE_VERSION = 1

BatchAttachmentOutcome: TypeAlias = Literal[
    "processing",
    "succeeded",
    "partial",
    "partial_processed",
    "retry_scheduled",
    "requires_user_action",
]
BatchAttachmentChildExecutor: TypeAlias = Callable[[str], bool]
BatchAttachmentClock: TypeAlias = Callable[[], datetime]
BatchAttachmentTimer: TypeAlias = Callable[[], float]


class _BatchAttachmentItem(TypedDict):
    file_id: str
    status: Literal["processing", "confirmed", "requires_user_action", "failed"]
    job_ref: str
    next_action: str | None
    error_code: str | None
    failure_reason: str | None


class _BatchAttachmentSummary(TypedDict):
    source_batch_id: str
    status: Literal["processing", "completed"]
    total_files: int
    auto_confirmed_count: int
    requires_user_action_count: int
    failed_count: int
    processing_count: int
    items: list[_BatchAttachmentItem]


@dataclass(frozen=True, slots=True)
class BatchAttachmentRuntimeResult:
    job_id: str
    source_batch_id: str
    outcome: BatchAttachmentOutcome
    processed_count: int
    failed_count: int
    requires_user_action_count: int
    timed_out: bool = False


@dataclass(frozen=True, slots=True)
class _BatchAttachmentJobRecord:
    job_id: str
    company_id: str
    source_batch_id: str
    source_channel: str
    initiator_id: str
    attempt_count: int
    max_attempts: int
    retryable: bool


@dataclass(frozen=True, slots=True)
class _BatchAttachmentRecoveryClaim:
    job: _BatchAttachmentJobRecord
    branch: Literal["finalize", "fail"]


class BatchAttachmentRuntime:
    def __init__(
        self,
        *,
        child_executor: BatchAttachmentChildExecutor | None = None,
        clock: BatchAttachmentClock | None = None,
        timeout_seconds: int = BATCH_ATTACHMENT_LEASE_SECONDS,
        timer: BatchAttachmentTimer | None = None,
    ) -> None:
        self._child_executor = child_executor or _default_child_executor
        self._clock = clock or _utc_now
        self._timeout_seconds = timeout_seconds
        self._timer = timer or perf_counter

    def process(self, job_id: str | None = None) -> BatchAttachmentRuntimeResult | None:
        now = self._clock()
        started_at = self._timer()
        claim = _claim_next_batch_job(job_id=job_id, now=now)
        if claim is None:
            return None
        if isinstance(claim, _BatchAttachmentRecoveryClaim):
            if claim.branch == "fail":
                _mark_recovered_retry_exhausted(job=claim.job, now=self._clock())
                return None
            context = get_batch_context(
                company_id=claim.job.company_id,
                source_batch_id=claim.job.source_batch_id,
            )
            summary = _refresh_batch_status(
                company_id=claim.job.company_id,
                source_batch_id=claim.job.source_batch_id,
            )
            return _finalize_parent_from_summary(
                job=claim.job,
                summary=summary,
                batch_hash=context.batch_hash,
                processed_count=0,
                now=self._clock(),
            )

        job = claim
        context = get_batch_context(
            company_id=job.company_id,
            source_batch_id=job.source_batch_id,
        )
        processed_count, timed_out = self._dispatch_existing_children(
            job=job,
            context=context,
            started_at=started_at,
        )
        summary = _refresh_batch_status(
            company_id=job.company_id,
            source_batch_id=job.source_batch_id,
        )
        if timed_out:
            return _mark_parent_partial_processed(
                job=job,
                summary=summary,
                batch_hash=context.batch_hash,
                processed_count=processed_count,
                now=self._clock(),
            )
        return _finalize_parent_from_summary(
            job=job,
            summary=summary,
            batch_hash=context.batch_hash,
            processed_count=processed_count,
            now=self._clock(),
        )

    def _dispatch_existing_children(
        self,
        *,
        job: _BatchAttachmentJobRecord,
        context: BatchAttachmentContext,
        started_at: float,
    ) -> tuple[int, bool]:
        processed_count = 0
        for item in context.items:
            if self._timer() - started_at >= self._timeout_seconds:
                return processed_count, True
            snapshot = load_ocr_job_snapshot(
                company_id=job.company_id,
                source_file_id=item.source_file_id,
            )
            if snapshot is not None and snapshot.task_state is TaskState.QUEUED:
                _log_attachment_event(
                    event="batch_attachment_child_dispatched",
                    parent_job_id=job.job_id,
                    attachment_id=item.source_file_id,
                    child_job_id=snapshot.job_id,
                    outcome="queued",
                )
                if self._child_executor(snapshot.job_id):
                    processed_count += 1

            refreshed_snapshot = load_ocr_job_snapshot(
                company_id=job.company_id,
                source_file_id=item.source_file_id,
            )
            _log_attachment_event(
                event="batch_attachment_child_collected",
                parent_job_id=job.job_id,
                attachment_id=item.source_file_id,
                child_job_id=refreshed_snapshot.job_id if refreshed_snapshot else None,
                outcome=_snapshot_outcome(refreshed_snapshot),
            )
        return processed_count, False


def process_queued_batch_attachment_job(
    job_id: str | None = None,
) -> BatchAttachmentRuntimeResult | None:
    return BatchAttachmentRuntime().process(job_id)


def _claim_next_batch_job(
    *,
    job_id: str | None,
    now: datetime,
) -> _BatchAttachmentJobRecord | _BatchAttachmentRecoveryClaim | None:
    engine = get_engine()
    with engine.begin() as connection:
        statement = (
            select(jobs)
            .where(
                jobs.c.job_type == BATCH_ATTACHMENT_JOB_TYPE,
                jobs.c.task_state.in_(
                    (
                        TaskState.QUEUED.value,
                        TaskState.RUNNING.value,
                        TaskState.REQUIRES_USER_ACTION.value,
                    )
                ),
            )
            .order_by(jobs.c.created_at)
        )
        if job_id is not None:
            statement = statement.where(jobs.c.id == job_id)

        for row in connection.execute(statement).mappings().all():
            manifest_rows = _load_manifest_rows(connection, str(row["id"]))
            # 中文说明：pickup 分支必须先经过 unified recovery adapter。
            # adapter 负责把 parent/manifest/child snapshot 事实收口成共享
            # `recover_job` decision；worker 这里只消费 claim/finalize/fail/skip，
            # 不再用本地 `lease IS NULL or <= now` 直接决定是否抢占。
            recovery_decision = resolve_batch_attachment_recovery_branch(
                row,
                manifest_rows,
                now=now,
            )
            if recovery_decision.branch == "skip":
                continue
            if recovery_decision.branch == "finalize":
                return _BatchAttachmentRecoveryClaim(
                    job=_row_to_job_record(row),
                    branch="finalize",
                )
            if recovery_decision.branch == "fail":
                return _BatchAttachmentRecoveryClaim(
                    job=_row_to_job_record(row),
                    branch="fail",
                )

            lock_row = recovery_decision.current_item
            if lock_row is None:
                continue
            claimed = _try_claim_batch_job(
                connection,
                row=row,
                lock_row=lock_row,
                now=now,
            )
            if claimed is not None:
                return claimed
    return None


def _try_claim_batch_job(
    connection: Connection,
    *,
    row: RowMapping,
    lock_row: RowMapping | dict[str, object],
    now: datetime,
) -> _BatchAttachmentJobRecord | None:
    job_id = str(row["id"])
    lock_owner = _lock_owner(job_id)
    lease_expires_at = now + timedelta(seconds=BATCH_ATTACHMENT_LEASE_SECONDS)

    # parent batch 没有独立 lock_token 字段，因此抢占必须先在
    # manifest item 上完成带租约条件的原子更新，再推进 parent。这样即使两个
    # worker 同时读到 queued parent，第二个 worker 也会被数据库里的未来租约挡住。
    item_update_result = connection.execute(
        update(job_items)
        .where(
            job_items.c.id == lock_row["id"],
            job_items.c.job_id == job_id,
            or_(
                job_items.c.lease_expires_at.is_(None),
                job_items.c.lease_expires_at <= now,
            ),
        )
        .values(
            task_state=TaskState.RUNNING.value,
            attempt_count=job_items.c.attempt_count + 1,
            lease_owner=lock_owner,
            lease_expires_at=lease_expires_at,
            heartbeat_at=now,
            last_error=None,
            started_at=func.coalesce(job_items.c.started_at, now),
            finished_at=None,
            updated_at=now,
        )
    )
    if item_update_result.rowcount != 1:
        return None

    update_result = connection.execute(
        update(jobs)
        .where(
            jobs.c.id == job_id,
            jobs.c.job_type == BATCH_ATTACHMENT_JOB_TYPE,
            jobs.c.task_state.in_((TaskState.QUEUED.value, TaskState.RUNNING.value)),
        )
        .values(
            task_state=TaskState.RUNNING.value,
            latest_message="batch attachment processing",
            attempt_count=jobs.c.attempt_count + 1,
            failure_reason=None,
            timeout_reason=None,
            started_at=func.coalesce(jobs.c.started_at, now),
            current_job_item_id=lock_row["id"],
            updated_at=now,
        )
    )
    if update_result.rowcount != 1:
        _release_failed_parent_claim(
            connection,
            lock_row=lock_row,
            lock_owner=lock_owner,
            lease_expires_at=lease_expires_at,
            now=now,
        )
        return None

    refreshed = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
    return _row_to_job_record(refreshed)


def _release_failed_parent_claim(
    connection: Connection,
    *,
    lock_row: RowMapping | dict[str, object],
    lock_owner: str,
    lease_expires_at: datetime,
    now: datetime,
) -> None:
    # 极端情况下 manifest item 已拿到租约，但 parent job 被其他事务终结。
    # 这里只释放本次刚写入的租约，避免误清理其他 worker 后续成功抢到的新租约。
    connection.execute(
        update(job_items)
        .where(
            job_items.c.id == lock_row["id"],
            job_items.c.lease_owner == lock_owner,
            job_items.c.lease_expires_at == lease_expires_at,
        )
        .values(
            task_state=lock_row["task_state"],
            attempt_count=lock_row["attempt_count"],
            lease_owner=lock_row["lease_owner"],
            lease_expires_at=lock_row["lease_expires_at"],
            heartbeat_at=lock_row["heartbeat_at"],
            last_error=lock_row["last_error"],
            started_at=lock_row["started_at"],
            finished_at=lock_row["finished_at"],
            updated_at=now,
        )
    )


def _finalize_parent_from_summary(
    *,
    job: _BatchAttachmentJobRecord,
    summary: _BatchAttachmentSummary,
    batch_hash: str,
    processed_count: int,
    now: datetime,
) -> BatchAttachmentRuntimeResult:
    # batch parent 的终态只汇总“这批附件是否都完成收口”，不重放
    # 单文件 OCR 业务语义。这里把 all-success、partial、all-failed retry 和
    # retry exhausted 四类结果显式拆开，避免把单个附件失败误写成 parent failed。
    total_files = int(summary["total_files"])
    failed_count = int(summary["failed_count"])
    action_count = int(summary["requires_user_action_count"])

    if int(summary["processing_count"]) > 0:
        outcome: BatchAttachmentOutcome = "processing"
        _mark_parent_processing(job=job, now=now)
    elif total_files > 0 and failed_count == total_files:
        if job.retryable and job.attempt_count < job.max_attempts:
            outcome = "retry_scheduled"
            _schedule_retry(job=job, now=now)
        else:
            outcome = "requires_user_action"
            _mark_requires_manual_action(job=job, now=now)
            _emit_parent_summary_notification(
                job=job,
                event_type="requires_user_action",
                task_state=TaskState.REQUIRES_USER_ACTION,
                summary=summary,
                now=now,
            )
    elif failed_count > 0:
        outcome = "partial"
        _mark_parent_terminal(
            job=job,
            verification_status=VerificationStatus.FAIL,
            latest_message="batch attachment processing completed with partial failures",
            now=now,
        )
        _emit_parent_summary_notification(
            job=job,
            event_type="completed",
            task_state=TaskState.SUCCEEDED,
            summary=summary,
            now=now,
        )
    else:
        outcome = "succeeded"
        verification_status = (
            VerificationStatus.WARN if action_count > 0 else VerificationStatus.PASS
        )
        _mark_parent_terminal(
            job=job,
            verification_status=verification_status,
            latest_message="batch attachment processing completed",
            now=now,
        )
        _emit_parent_summary_notification(
            job=job,
            event_type=(
                "completed_with_warning"
                if verification_status is VerificationStatus.WARN
                else "completed"
            ),
            task_state=TaskState.SUCCEEDED,
            summary=summary,
            now=now,
        )

    _log_parent_finalized(
        job=job,
        outcome=outcome,
        failed_count=failed_count,
        action_count=action_count,
        total_files=total_files,
        success_count=int(summary["auto_confirmed_count"]),
        batch_hash=batch_hash,
        timed_out=False,
    )
    return BatchAttachmentRuntimeResult(
        job_id=job.job_id,
        source_batch_id=job.source_batch_id,
        outcome=outcome,
        processed_count=processed_count,
        failed_count=failed_count,
        requires_user_action_count=action_count,
    )


def _mark_parent_partial_processed(
    *,
    job: _BatchAttachmentJobRecord,
    summary: _BatchAttachmentSummary,
    batch_hash: str,
    processed_count: int,
    now: datetime,
) -> BatchAttachmentRuntimeResult:
    failed_count = int(summary["failed_count"])
    action_count = int(summary["requires_user_action_count"])
    with get_engine().begin() as connection:
        current_job = connection.execute(
            select(jobs.c.current_job_item_id).where(jobs.c.id == job.job_id)
        ).mappings().one()
        current_item_id = current_job["current_job_item_id"]
        if current_item_id is not None:
            # partial_processed 只是本轮 worker 预算耗尽的派生 outcome。
            # manifest item 仍使用既有 task_state，并保留租约让下一轮在 lease 到期后
            # 继续恢复；不能写入新的 partial_processed 状态值。
            connection.execute(
                update(job_items)
                .where(job_items.c.id == current_item_id)
                .values(
                    lease_owner=_lock_owner(job.job_id),
                    lease_expires_at=now + timedelta(seconds=BATCH_ATTACHMENT_LEASE_SECONDS),
                    heartbeat_at=now,
                    updated_at=now,
                )
            )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job.job_id)
            .values(
                task_state=TaskState.RUNNING.value,
                latest_message="batch attachment processing partially processed",
                timeout_reason=_PARTIAL_TIMEOUT_REASON,
                finished_at=None,
                updated_at=now,
            )
        )

    _log_parent_finalized(
        job=job,
        outcome="partial_processed",
        failed_count=failed_count,
        action_count=action_count,
        total_files=int(summary["total_files"]),
        success_count=int(summary["auto_confirmed_count"]),
        batch_hash=batch_hash,
        timed_out=True,
    )
    return BatchAttachmentRuntimeResult(
        job_id=job.job_id,
        source_batch_id=job.source_batch_id,
        outcome="partial_processed",
        processed_count=processed_count,
        failed_count=failed_count,
        requires_user_action_count=action_count,
        timed_out=True,
    )


def _mark_parent_processing(*, job: _BatchAttachmentJobRecord, now: datetime) -> None:
    with get_engine().begin() as connection:
        current_job = connection.execute(
            select(jobs.c.current_job_item_id).where(jobs.c.id == job.job_id)
        ).mappings().one()
        current_item_id = current_job["current_job_item_id"]
        if current_item_id is not None:
            # `sync_batch_context_state()` 会按处理优先级重选
            # `current_job_item_id`，新 current item 可能不是 claim 时加锁的那一行。
            # parent 仍处于 running 时必须把租约搬到新的 current item，防止下一轮
            # worker 在子任务未完成时重复 claim 同一个批次。
            connection.execute(
                update(job_items)
                .where(job_items.c.id == current_item_id)
                .values(
                    lease_owner=_lock_owner(job.job_id),
                    lease_expires_at=now + timedelta(seconds=BATCH_ATTACHMENT_LEASE_SECONDS),
                    heartbeat_at=now,
                    updated_at=now,
                )
            )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job.job_id)
            .values(
                task_state=TaskState.RUNNING.value,
                latest_message="batch attachment processing",
                finished_at=None,
                updated_at=now,
            )
        )


def _mark_parent_terminal(
    *,
    job: _BatchAttachmentJobRecord,
    verification_status: VerificationStatus,
    latest_message: str,
    now: datetime,
) -> None:
    with get_engine().begin() as connection:
        _clear_manifest_leases(connection, job_id=job.job_id, now=now)
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job.job_id)
            .values(
                task_state=TaskState.SUCCEEDED.value,
                verification_status=verification_status.value,
                latest_message=latest_message,
                failure_reason=None,
                timeout_reason=None,
                finished_at=now,
                updated_at=now,
            )
        )


def _schedule_retry(*, job: _BatchAttachmentJobRecord, now: datetime) -> None:
    backoff_seconds = _backoff_seconds(job.attempt_count)
    lease_expires_at = now + timedelta(seconds=backoff_seconds)
    with get_engine().begin() as connection:
        failed_item = _first_manifest_item_by_state(
            connection,
            job_id=job.job_id,
            state=TaskState.FAILED,
        )
        current_item_id = str(failed_item["id"]) if failed_item is not None else None
        if failed_item is not None:
            connection.execute(
                update(job_items)
                .where(job_items.c.id == failed_item["id"])
                .values(
                    task_state=TaskState.QUEUED.value,
                    lease_owner=_lock_owner(job.job_id),
                    lease_expires_at=lease_expires_at,
                    heartbeat_at=None,
                    updated_at=now,
                )
            )

        # 没有 `next_retry_at` 时用当前 manifest item 的 lease 作为延迟门禁。
        # parent 回到 queued 后，下一轮 claim 会先检查这个 lease；到期前不会再次调用
        # 子 OCR executor，从而满足退避与同 attachment 不重复派单的边界。
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job.job_id)
            .values(
                task_state=TaskState.QUEUED.value,
                verification_status=VerificationStatus.FAIL.value,
                latest_message="batch attachment processing retry scheduled",
                failure_reason=_RETRY_FAILURE_REASON,
                current_job_item_id=current_item_id,
                finished_at=None,
                updated_at=now,
            )
        )


def _mark_requires_manual_action(*, job: _BatchAttachmentJobRecord, now: datetime) -> None:
    with get_engine().begin() as connection:
        failed_item = _first_manifest_item_by_state(
            connection,
            job_id=job.job_id,
            state=TaskState.FAILED,
        )
        current_item_id = str(failed_item["id"]) if failed_item is not None else None
        _clear_manifest_leases(connection, job_id=job.job_id, now=now)
        if failed_item is not None:
            connection.execute(
                update(job_items)
                .where(job_items.c.id == failed_item["id"])
                .values(
                    task_state=TaskState.REQUIRES_USER_ACTION.value,
                    blocked_action_type=_MANUAL_REVIEW_ACTION,
                    action_token=None,
                    action_expires_at=None,
                    lease_owner=None,
                    lease_expires_at=None,
                    heartbeat_at=now,
                    updated_at=now,
                )
            )

        # 这里遵循任务卡“3 次后置为 requires_user_action”的验收要求，
        # 但不创建 work_item/action_token；这是操作员可见的人工介入状态，不是可由
        # 用户卡片直接提交的完整恢复动作，避免在本任务越界新增 action-token 语义。
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job.job_id)
            .values(
                task_state=TaskState.REQUIRES_USER_ACTION.value,
                verification_status=VerificationStatus.FAIL.value,
                retryable=False,
                required_actor_role="finance",
                current_job_item_id=current_item_id,
                deadline_at=None,
                latest_message=(
                    "batch attachment processing requires manual intervention after 3 attempts"
                ),
                failure_reason=_RETRY_EXHAUSTED_REASON,
                finished_at=None,
                updated_at=now,
            )
        )


def _mark_recovered_retry_exhausted(
    *,
    job: _BatchAttachmentJobRecord,
    now: datetime,
) -> None:
    with get_engine().begin() as connection:
        current_job = connection.execute(
            select(jobs.c.current_job_item_id).where(jobs.c.id == job.job_id)
        ).mappings().one()
        current_item_id = current_job["current_job_item_id"]
        _clear_manifest_leases(connection, job_id=job.job_id, now=now)
        if current_item_id is not None:
            # 中文说明：这是 restart recovery 的 retry budget 兜底，不是正常
            # all-failed summary 的人工介入分支。这里只把当前执行项失败收口，
            # 不创建 action token/work_item，也不调用 child OCR 或重排队。
            connection.execute(
                update(job_items)
                .where(job_items.c.id == current_item_id)
                .values(
                    task_state=TaskState.FAILED.value,
                    lease_owner=None,
                    lease_expires_at=None,
                    heartbeat_at=now,
                    last_error=_RECOVERY_RETRY_EXHAUSTED_REASON,
                    finished_at=now,
                    updated_at=now,
                )
            )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job.job_id)
            .values(
                task_state=TaskState.FAILED.value,
                verification_status=VerificationStatus.FAIL.value,
                latest_message="batch attachment recovery failed after retry budget exhausted",
                failure_reason=_RECOVERY_RETRY_EXHAUSTED_REASON,
                timeout_reason=_RECOVERY_RETRY_EXHAUSTED_REASON,
                finished_at=now,
                updated_at=now,
            )
        )


def _emit_parent_summary_notification(
    *,
    job: _BatchAttachmentJobRecord,
    event_type: str,
    task_state: TaskState,
    summary: _BatchAttachmentSummary,
    now: datetime,
) -> None:
    with get_engine().begin() as connection:
        # parent batch summary 是 Task Inbox 的用户可见摘要，不是业务事实来源。
        # message_version 固定在 parent summary 的稳定版本 1，并交给现有
        # notifications.dedupe_key 唯一约束兜底，避免 retry/recovery replay 重复轰炸。
        insert_task_notification(
            connection,
            job_id=job.job_id,
            company_id=job.company_id,
            recipient_id=job.initiator_id,
            channel=job.source_channel,
            event_type=event_type,
            job_type=BATCH_ATTACHMENT_JOB_TYPE,
            task_state=task_state.value,
            object_type="source_batch",
            object_id=job.source_batch_id,
            summary=_summary_notification_text(summary),
            required_actor_role=(
                "finance"
                if event_type in {"completed_with_warning", "requires_user_action"}
                or int(summary["failed_count"]) > 0
                else None
            ),
            next_action=(
                "review_batch"
                if event_type in {"completed_with_warning", "requires_user_action"}
                or int(summary["failed_count"]) > 0
                else None
            ),
            deeplink_url=f"/ocr/batch/{job.source_batch_id}",
            deadline_at=None,
            created_at=now,
            message_version=_SUMMARY_MESSAGE_VERSION,
            on_conflict="return_none",
        )


def _summary_notification_text(summary: _BatchAttachmentSummary) -> str:
    return (
        "batch OCR completed: "
        f"{summary['auto_confirmed_count']}/{summary['total_files']} confirmed, "
        f"{summary['requires_user_action_count']} require action, "
        f"{summary['failed_count']} failed"
    )


def _clear_manifest_leases(connection: Connection, *, job_id: str, now: datetime) -> None:
    connection.execute(
        update(job_items)
        .where(job_items.c.job_id == job_id)
        .values(
            lease_owner=None,
            lease_expires_at=None,
            heartbeat_at=now,
            updated_at=now,
        )
    )


def _load_manifest_rows(connection: Connection, job_id: str) -> list[RowMapping]:
    return list(
        connection.execute(
            select(job_items).where(job_items.c.job_id == job_id).order_by(job_items.c.seq_no)
        )
        .mappings()
        .all()
    )


def _current_or_first_manifest_row(
    job_row: RowMapping,
    manifest_rows: Sequence[RowMapping],
) -> RowMapping | None:
    current_id = job_row["current_job_item_id"]
    if current_id is not None:
        for manifest_row in manifest_rows:
            if manifest_row["id"] == current_id:
                return manifest_row
    return manifest_rows[0] if manifest_rows else None


def _first_manifest_item_by_state(
    connection: Connection,
    *,
    job_id: str,
    state: TaskState,
) -> RowMapping | None:
    return (
        connection.execute(
            select(job_items)
            .where(
                job_items.c.job_id == job_id,
                job_items.c.task_state == state.value,
            )
            .order_by(job_items.c.seq_no)
        )
        .mappings()
        .first()
    )


def _has_future_lease(row: RowMapping, *, now: datetime) -> bool:
    lease_expires_at = _as_utc_datetime(row["lease_expires_at"])
    return lease_expires_at is not None and lease_expires_at > now


def _snapshot_outcome(snapshot: OcrJobSnapshot | None) -> str:
    if snapshot is None:
        return "missing_child_job"
    task_state = snapshot.task_state
    verification_status = snapshot.verification_status
    if verification_status is VerificationStatus.FAIL:
        return "failed"
    if task_state is TaskState.REQUIRES_USER_ACTION:
        return "requires_user_action"
    if task_state is TaskState.SUCCEEDED:
        return "confirmed"
    if task_state in {TaskState.PENDING, TaskState.QUEUED, TaskState.RUNNING}:
        return "processing"
    return "failed"


def _refresh_batch_status(
    *,
    company_id: str,
    source_batch_id: str,
) -> _BatchAttachmentSummary:
    context = get_batch_context(company_id=company_id, source_batch_id=source_batch_id)
    # runtime 不能导入 application.batch_attachment，否则会拉起 OCR tool
    # registry 和完整 skills 分析栈。这里仅复制 GET summary 的只读投影边界：
    # 读取 manifest + 已有 OCR job snapshot，再交给 store 的 sync helper 回写 parent
    # item 状态；不创建新 child job，不解析文件，也不改变 OCR 业务状态机。
    items = [
        _project_manifest_item(company_id=company_id, manifest_item=manifest_item)
        for manifest_item in context.items
    ]
    summary = _build_batch_summary(source_batch_id=source_batch_id, items=items)
    sync_batch_context_state(
        company_id=company_id,
        source_batch_id=source_batch_id,
        items=summary["items"],
    )
    return summary


def _project_manifest_item(
    *,
    company_id: str,
    manifest_item: BatchAttachmentManifestItem,
) -> _BatchAttachmentItem:
    snapshot = load_ocr_job_snapshot(
        company_id=company_id,
        source_file_id=manifest_item.source_file_id,
    )
    if snapshot is not None:
        return _project_ocr_snapshot(snapshot)
    if manifest_item.error_code is not None:
        return {
            "file_id": manifest_item.source_file_id,
            "status": "failed",
            "job_ref": f"batch_manifest_item:{manifest_item.id}",
            "next_action": manifest_item.next_action or "retry_batch",
            "error_code": manifest_item.error_code,
            "failure_reason": manifest_item.failure_reason
            or "batch manifest item failed before child dispatch",
        }
    return {
        "file_id": manifest_item.source_file_id,
        "status": "processing",
        "job_ref": f"batch_manifest_item:{manifest_item.id}",
        "next_action": None,
        "error_code": None,
        "failure_reason": None,
    }


def _project_ocr_snapshot(snapshot: OcrJobSnapshot) -> _BatchAttachmentItem:
    # 这段映射保持和批量 API 的用户可见收口一致。`verification_status=FAIL`
    # 优先暴露为文件级 failed；WARN 或 requires_user_action 则留给桌面端集中处理。
    # parent runtime 只消费这些 item 状态，不把 OCR 的内部 checker 结果重新解释一遍。
    if snapshot.task_state in {TaskState.PENDING, TaskState.QUEUED, TaskState.RUNNING}:
        return {
            "file_id": snapshot.source_file_id,
            "status": "processing",
            "job_ref": f"invoice_ocr:{snapshot.job_id}",
            "next_action": None,
            "error_code": None,
            "failure_reason": None,
        }
    if snapshot.verification_status is VerificationStatus.FAIL:
        return {
            "file_id": snapshot.source_file_id,
            "status": "failed",
            "job_ref": f"invoice_ocr:{snapshot.job_id}",
            "next_action": _failed_next_action(snapshot),
            "error_code": snapshot.error_code or OCR_RESULT_FAILED_ERROR_CODE,
            "failure_reason": "OCR result failed verification",
        }
    if snapshot.task_state is TaskState.REQUIRES_USER_ACTION:
        return {
            "file_id": snapshot.source_file_id,
            "status": "requires_user_action",
            "job_ref": f"invoice_ocr:{snapshot.job_id}",
            "next_action": snapshot.required_action_type,
            "error_code": None,
            "failure_reason": None,
        }
    if (
        snapshot.task_state is TaskState.SUCCEEDED
        and snapshot.verification_status is VerificationStatus.WARN
    ):
        return {
            "file_id": snapshot.source_file_id,
            "status": "requires_user_action",
            "job_ref": f"invoice_ocr:{snapshot.job_id}",
            "next_action": snapshot.required_action_type or "confirm_fields",
            "error_code": None,
            "failure_reason": None,
        }
    if snapshot.task_state is TaskState.SUCCEEDED:
        return {
            "file_id": snapshot.source_file_id,
            "status": "confirmed",
            "job_ref": f"invoice_ocr:{snapshot.job_id}",
            "next_action": None,
            "error_code": None,
            "failure_reason": None,
        }
    return {
        "file_id": snapshot.source_file_id,
        "status": "failed",
        "job_ref": f"invoice_ocr:{snapshot.job_id}",
        "next_action": _failed_next_action(snapshot),
        "error_code": snapshot.error_code or OCR_RESULT_FAILED_ERROR_CODE,
        "failure_reason": "invoice OCR job did not complete successfully",
    }


def _failed_next_action(snapshot: OcrJobSnapshot) -> str:
    if snapshot.required_action_type is not None:
        return snapshot.required_action_type
    if snapshot.error_code in {"LEASE_EXPIRED", "TIMEOUT", "USER_ACTION_DEADLINE_EXCEEDED"}:
        return "retry_batch"
    return "contact_support"


def _build_batch_summary(
    *,
    source_batch_id: str,
    items: Sequence[_BatchAttachmentItem],
) -> _BatchAttachmentSummary:
    processing_count = sum(1 for item in items if item["status"] == "processing")
    failed_count = sum(1 for item in items if item["status"] == "failed")
    action_count = sum(1 for item in items if item["status"] == "requires_user_action")
    return {
        "source_batch_id": source_batch_id,
        "status": "processing" if processing_count else "completed",
        "total_files": len(items),
        "auto_confirmed_count": sum(1 for item in items if item["status"] == "confirmed"),
        "requires_user_action_count": action_count,
        "failed_count": failed_count,
        "processing_count": processing_count,
        "items": list(items),
    }


def _row_to_job_record(row: RowMapping) -> _BatchAttachmentJobRecord:
    return _BatchAttachmentJobRecord(
        job_id=str(row["id"]),
        company_id=str(row["company_id"]),
        source_batch_id=str(row["business_ref_id"]),
        source_channel=str(row["source_channel"]),
        initiator_id=str(row["initiator_id"]),
        attempt_count=int(row["attempt_count"]),
        max_attempts=int(row["max_attempts"]),
        retryable=bool(row["retryable"]),
    )


def _backoff_seconds(attempt_count: int) -> int:
    if attempt_count <= 1:
        return 2
    if attempt_count == 2:
        return 4
    return 8


def _lock_owner(job_id: str) -> str:
    return f"{_LOCK_OWNER_PREFIX}:{job_id}"


def _as_utc_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _default_child_executor(job_id: str) -> bool:
    from keeya_worker.runtime.ocr import process_queued_ocr_job

    return process_queued_ocr_job(job_id)


def _log_attachment_event(
    *,
    event: str,
    parent_job_id: str,
    attachment_id: str,
    child_job_id: str | None,
    outcome: str,
    ) -> None:
    logger.info(
        f"{event} %s",
        {
            "job_id": child_job_id,
            "parent_job_id": parent_job_id,
            "attachment_id": attachment_id,
            "outcome": outcome,
        },
    )


def _log_parent_finalized(
    *,
    job: _BatchAttachmentJobRecord,
    outcome: BatchAttachmentOutcome,
    failed_count: int,
    action_count: int,
    total_files: int,
    success_count: int,
    batch_hash: str | None,
    timed_out: bool,
) -> None:
    logger.info(
        "batch_attachment_parent_finalized %s",
        {
            "job_id": job.job_id,
            "parent_job_id": job.job_id,
            "attachment_id": None,
            "outcome": outcome,
            "failed_count": failed_count,
            "requires_user_action_count": action_count,
        },
    )
    reason_code = (
        "batch_runtime_timeout"
        if timed_out
        else (
            "batch_completed_with_failures"
            if failed_count > 0
            else (
                "batch_completed_with_warnings"
                if action_count > 0
                else "batch_completed"
            )
        )
    )
    for telemetry_event in build_batch_ocr_telemetry_events(
        company_id=job.company_id,
        role="finance",
        channel=job.source_channel,
        job_id=job.job_id,
        batch_id=job.job_id,
        source_batch_id=job.source_batch_id,
        batch_hash=batch_hash,
        file_count=total_files,
        success_count=success_count,
        warn_count=action_count,
        fail_count=failed_count,
        reason_code=reason_code,
        required_action_type=(
            _MANUAL_REVIEW_ACTION if outcome == "requires_user_action" else None
        ),
        prompt_version=None,
        model_version=None,
        occurred_at=_utc_now().isoformat().replace("+00:00", "Z"),
        partial_processed=timed_out,
    ):
        logger.info("batch_attachment_telemetry %s", telemetry_event)
