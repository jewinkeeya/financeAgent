from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import IntegrityError

from keeya_api.infra.database import get_engine
from keeya_api.infra.job_check_result_store import record_current_version_job_check_result
from keeya_api.infra.task_notification_store import (
    insert_task_notification,
    latest_task_message_version,
)
from keeya_domain import Channel, RequestSource, SourceChannel, TaskState, VerificationStatus
from migrations.schema import audit_logs, job_items, jobs

CLASSIFICATION_JOB_TYPE = "classification"
RECONCILIATION_JOB_TYPE = "reconciliation"
CLASSIFICATION_CHECKER_NAME = "classification_checker"
CLASSIFICATION_CHECKER_RULE_VERSION = "classification_checker_v1"
RECONCILIATION_CHECKER_NAME = "reconciliation_checker"
RECONCILIATION_CHECKER_RULE_VERSION = "reconciliation_checker_v1"
CLASSIFICATION_BUSINESS_REF_TYPE = "classification_period"
RECONCILIATION_BUSINESS_REF_TYPE = "reconciliation_scope"
CLASSIFICATION_SOURCE_BUSINESS_REF_TYPE = "classification_source_file"
RECONCILIATION_SOURCE_BUSINESS_REF_TYPE = "reconciliation_source_file"
CLASSIFICATION_TASK_ITEM_KEYS: tuple[str, ...] = (
    "prepare_input",
    "run_business_logic",
    "run_checker",
    "publish_notification",
)
_CLASSIFICATION_SOURCE_PREFIX = "classification:v1:s:"
_RECONCILIATION_SOURCE_PREFIX = "reconciliation:v1:s:"
_ACTIVE_SUFFIX = ":active"
CLASSIFICATION_TASK_LEASE_TTL_SECONDS = 30
_TASK_JOB_TYPES = (CLASSIFICATION_JOB_TYPE, RECONCILIATION_JOB_TYPE)
_TERMINAL_TASK_STATES = frozenset(
    {
        TaskState.SUCCEEDED,
        TaskState.FAILED,
        TaskState.CANCELLED,
        TaskState.EXPIRED,
    }
)
_REQUEST_SOURCE_BY_SOURCE_CHANNEL = {
    SourceChannel.DESKTOP: RequestSource.PAGE_ACTION,
    SourceChannel.TEAM_BOT: RequestSource.BOT_CARD,
    SourceChannel.SHARE: RequestSource.WEBHOOK,
    SourceChannel.SYSTEM: RequestSource.SCHEDULER,
}


@dataclass(frozen=True, slots=True)
class ClassificationTaskSubmission:
    job_id: str
    task_state: TaskState
    is_new: bool


@dataclass(frozen=True, slots=True)
class ClassificationTaskJobRecord:
    job_id: str
    company_id: str
    job_type: str
    source_channel: SourceChannel
    initiator_id: str
    business_ref_type: str
    business_ref_id: str
    task_state: TaskState
    verification_status: VerificationStatus
    dedupe_key: str
    job_version: int
    latest_message: str | None
    failure_reason: str | None
    current_job_item_id: str | None


@dataclass(frozen=True, slots=True)
class ClassificationTaskRunningClaim:
    acquired: bool
    job: ClassificationTaskJobRecord | None


def create_classification_task_submission(
    *,
    company_id: str,
    initiator_id: str,
    source_channel: SourceChannel,
    job_type: str,
    business_ref_type: str,
    business_ref_id: str,
    active_dedupe_key: str,
    accepted_message: str,
) -> ClassificationTaskSubmission:
    try:
        return _create_classification_task_submission_once(
            company_id=company_id,
            initiator_id=initiator_id,
            source_channel=source_channel,
            job_type=job_type,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            active_dedupe_key=active_dedupe_key,
            accepted_message=accepted_message,
        )
    except IntegrityError:
        # 并发受理时，两个请求可能同时通过前置查询并竞争同一个
        # `(company_id, dedupe_key)` 唯一约束。这里不生成第二条任务，而是在事务回滚
        # 后重新读取已占位的活跃任务，保持 API 的幂等返回语义。
        existing = get_active_classification_task_by_dedupe(
            company_id=company_id,
            job_type=job_type,
            active_dedupe_key=active_dedupe_key,
        )
        if existing is None:
            raise
        return ClassificationTaskSubmission(
            job_id=existing.job_id,
            task_state=existing.task_state,
            is_new=False,
        )


def build_source_classification_active_dedupe_key(
    *,
    source_file_id: str,
    period_from: str,
    period_to: str,
) -> str:
    # source-intake key 是 PRD08 -> PRD09 的内部幂等协议，不改变公开
    # period 分类接口。key 同时携带 source_file_id 与 period，是为了让重复确认能回到
    # 同一个来源任务，而 worker 仍然只从可逆 period 段还原既有分类 request。
    source_scope = _len_prefixed_value(source_file_id)
    active_dedupe_key = (
        f"{_CLASSIFICATION_SOURCE_PREFIX}{source_scope}:p:{period_from}:{period_to}:active"
    )
    _assert_active_and_terminal_dedupe_lengths(active_dedupe_key)
    return active_dedupe_key


def build_source_reconciliation_active_dedupe_key(*, source_file_id: str) -> str:
    # source 级对账 intake 只表示某个已确认来源触发一次 PRD09 batch
    # 重评估，不把 source_file 本身当成对账可信结果；worker 解析后仍调用现有 batch
    # reconciliation contract（对账批处理请求契约），避免扩展共享
    # contracts（共享契约定义）或算法主体。
    source_scope = _len_prefixed_value(source_file_id)
    active_dedupe_key = f"{_RECONCILIATION_SOURCE_PREFIX}{source_scope}:b:active"
    _assert_active_and_terminal_dedupe_lengths(active_dedupe_key)
    return active_dedupe_key


def create_source_intake_task_submission(
    connection: Connection,
    *,
    company_id: str,
    initiator_id: str,
    source_channel: SourceChannel,
    job_type: str,
    business_ref_type: str,
    business_ref_id: str,
    active_dedupe_key: str,
    accepted_message: str,
) -> ClassificationTaskSubmission:
    # PRD09 source-intake 与公开 period/batch 任务的幂等语义不同。
    # 公开任务终态会释放 active key 允许用户主动重跑；source-intake 则必须在同一
    # source_file 重复确认、worker 终态改写后继续复用旧 job，防止下游重复分类/对账。
    # 因此 terminal-prefix 查询只放在这个专用 helper 内，不改通用受理路径。
    existing_job = _load_source_intake_job_by_dedupe(
        connection,
        company_id=company_id,
        job_type=job_type,
        active_dedupe_key=active_dedupe_key,
    )
    if existing_job is not None:
        return ClassificationTaskSubmission(
            job_id=str(existing_job["id"]),
            task_state=TaskState(str(existing_job["task_state"])),
            is_new=False,
        )

    try:
        return _insert_source_intake_task_submission(
            connection,
            company_id=company_id,
            initiator_id=initiator_id,
            source_channel=source_channel,
            job_type=job_type,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            active_dedupe_key=active_dedupe_key,
            accepted_message=accepted_message,
        )
    except IntegrityError:
        # 并发确认可能同时尝试插入同一个 active source key。插入放在
        # savepoint 内，唯一键冲突后可以继续使用外层事务重读 winner；如果 winner
        # 已经被 worker 改成 terminal key，prefix 查询同样能找到它。
        existing_after_conflict = _load_source_intake_job_by_dedupe(
            connection,
            company_id=company_id,
            job_type=job_type,
            active_dedupe_key=active_dedupe_key,
        )
        if existing_after_conflict is None:
            raise
        return ClassificationTaskSubmission(
            job_id=str(existing_after_conflict["id"]),
            task_state=TaskState(str(existing_after_conflict["task_state"])),
            is_new=False,
        )


def _insert_source_intake_task_submission(
    connection: Connection,
    *,
    company_id: str,
    initiator_id: str,
    source_channel: SourceChannel,
    job_type: str,
    business_ref_type: str,
    business_ref_id: str,
    active_dedupe_key: str,
    accepted_message: str,
) -> ClassificationTaskSubmission:
    now = _utc_now()
    job_id = str(uuid4())
    item_ids = {item_key: str(uuid4()) for item_key in CLASSIFICATION_TASK_ITEM_KEYS}
    with connection.begin_nested():
        connection.execute(
            jobs.insert().values(
                id=job_id,
                company_id=company_id,
                job_type=job_type,
                source_channel=source_channel.value,
                initiator_id=initiator_id,
                business_ref_type=business_ref_type,
                business_ref_id=business_ref_id,
                task_state=TaskState.QUEUED.value,
                verification_status=VerificationStatus.PENDING.value,
                dedupe_key=active_dedupe_key,
                latest_message=accepted_message,
                job_version=1,
                current_job_item_id=item_ids["prepare_input"],
                max_attempts=1,
                retryable=False,
                created_at=now,
                updated_at=now,
            )
        )
        _insert_task_items(connection, job_id=job_id, item_ids=item_ids, now=now)
        _insert_notification(
            connection,
            job_id=job_id,
            job_type=job_type,
            company_id=company_id,
            recipient_id=initiator_id,
            channel=Channel(source_channel.value),
            event_type="accepted",
            task_state=TaskState.QUEUED,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            summary=accepted_message,
        )
        _insert_audit_log(
            connection,
            company_id=company_id,
            actor_id=initiator_id,
            actor_role=None,
            action="job.created",
            object_type="job",
            object_id=job_id,
            request_source=_request_source_for_source_channel(source_channel),
            job_id=job_id,
            reason=active_dedupe_key,
            created_at=now,
        )
    return ClassificationTaskSubmission(
        job_id=job_id,
        task_state=TaskState.QUEUED,
        is_new=True,
    )


def _load_source_intake_job_by_dedupe(
    connection: Connection,
    *,
    company_id: str,
    job_type: str,
    active_dedupe_key: str,
) -> RowMapping | None:
    terminal_prefix = _terminal_dedupe_prefix(active_dedupe_key)
    return (
        connection.execute(
            select(jobs)
            .where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == job_type,
                (
                    (jobs.c.dedupe_key == active_dedupe_key)
                    | jobs.c.dedupe_key.like(f"{terminal_prefix}%")
                ),
            )
            .order_by(
                (jobs.c.dedupe_key == active_dedupe_key).desc(),
                jobs.c.created_at.asc(),
            )
        )
        .mappings()
        .first()
    )


def _create_classification_task_submission_once(
    *,
    company_id: str,
    initiator_id: str,
    source_channel: SourceChannel,
    job_type: str,
    business_ref_type: str,
    business_ref_id: str,
    active_dedupe_key: str,
    accepted_message: str,
) -> ClassificationTaskSubmission:
    engine = get_engine()
    with engine.begin() as connection:
        existing_job = connection.execute(
            select(jobs).where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == job_type,
                jobs.c.dedupe_key == active_dedupe_key,
            )
        ).mappings().one_or_none()
        if existing_job is not None:
            return ClassificationTaskSubmission(
                job_id=str(existing_job["id"]),
                task_state=TaskState(str(existing_job["task_state"])),
                is_new=False,
            )

        now = _utc_now()
        job_id = str(uuid4())
        item_ids = {item_key: str(uuid4()) for item_key in CLASSIFICATION_TASK_ITEM_KEYS}

        # 分类/对账任务采用“活跃 dedupe key 占位 + 终态释放”的模式。
        # `business_ref_id` 只保存短 hash，worker 重放请求时必须解析 `dedupe_key`，
        # 这样不会把 latest_message 或用户可见文案误当成业务请求真相源。
        connection.execute(
            jobs.insert().values(
                id=job_id,
                company_id=company_id,
                job_type=job_type,
                source_channel=source_channel.value,
                initiator_id=initiator_id,
                business_ref_type=business_ref_type,
                business_ref_id=business_ref_id,
                task_state=TaskState.QUEUED.value,
                verification_status=VerificationStatus.PENDING.value,
                dedupe_key=active_dedupe_key,
                latest_message=accepted_message,
                job_version=1,
                current_job_item_id=item_ids["prepare_input"],
                max_attempts=1,
                retryable=False,
                created_at=now,
                updated_at=now,
            )
        )
        _insert_task_items(connection, job_id=job_id, item_ids=item_ids, now=now)
        _insert_notification(
            connection,
            job_id=job_id,
            job_type=job_type,
            company_id=company_id,
            recipient_id=initiator_id,
            channel=Channel(source_channel.value),
            event_type="accepted",
            task_state=TaskState.QUEUED,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            summary=accepted_message,
        )
        _insert_audit_log(
            connection,
            company_id=company_id,
            actor_id=initiator_id,
            actor_role=None,
            action="job.created",
            object_type="job",
            object_id=job_id,
            request_source=_request_source_for_source_channel(source_channel),
            job_id=job_id,
            reason=active_dedupe_key,
            created_at=now,
        )
        return ClassificationTaskSubmission(
            job_id=job_id,
            task_state=TaskState.QUEUED,
            is_new=True,
        )


def get_active_classification_task_by_dedupe(
    *,
    company_id: str,
    job_type: str,
    active_dedupe_key: str,
) -> ClassificationTaskJobRecord | None:
    engine = get_engine()
    with engine.begin() as connection:
        row = connection.execute(
            select(jobs).where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == job_type,
                jobs.c.dedupe_key == active_dedupe_key,
            )
        ).mappings().one_or_none()
        if row is None:
            return None
        return _row_to_job_record(row)


def get_classification_task_job(job_id: str) -> ClassificationTaskJobRecord:
    engine = get_engine()
    with engine.begin() as connection:
        return _row_to_job_record(_load_task_job_row(connection, job_id=job_id))


def get_next_queued_classification_task_job(
    job_id: str | None = None,
) -> ClassificationTaskJobRecord | None:
    engine = get_engine()
    with engine.begin() as connection:
        statement = select(jobs).where(
            jobs.c.job_type.in_(_TASK_JOB_TYPES),
            jobs.c.task_state == TaskState.QUEUED.value,
        )
        if job_id is not None:
            statement = statement.where(jobs.c.id == job_id)
        row = connection.execute(statement.order_by(jobs.c.created_at)).mappings().first()
        if row is None:
            return None
        return _row_to_job_record(row)


def mark_classification_task_running(job_id: str) -> ClassificationTaskRunningClaim:
    engine = get_engine()
    now = _utc_now()
    lease_expires_at = now + timedelta(seconds=CLASSIFICATION_TASK_LEASE_TTL_SECONDS)
    with engine.begin() as connection:
        # worker 抢占必须由 DB 原子条件更新决定，而不是由调用方先查后写。
        # 只有仍处于 queued 的任务能被本次 worker 拿到；第二个 worker 即使拿到同一个
        # job_id，也只能看到 rowcount=0 并 no-op，不能再次调用分类/对账业务 service。
        update_result = connection.execute(
            update(jobs)
            .where(
                jobs.c.id == job_id,
                jobs.c.job_type.in_(_TASK_JOB_TYPES),
                jobs.c.task_state == TaskState.QUEUED.value,
            )
            .values(
                task_state=TaskState.RUNNING.value,
                latest_message="classification task running",
                attempt_count=jobs.c.attempt_count + 1,
                failure_reason=None,
                timeout_reason=None,
                started_at=func.coalesce(jobs.c.started_at, now),
                updated_at=now,
            )
        )
        if update_result.rowcount != 1:
            row = connection.execute(
                select(jobs).where(jobs.c.id == job_id, jobs.c.job_type.in_(_TASK_JOB_TYPES))
            ).mappings().one_or_none()
            return ClassificationTaskRunningClaim(
                acquired=False,
                job=_row_to_job_record(row) if row is not None else None,
            )

        item_map = _load_job_item_map(connection, job_id)
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["prepare_input"]["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                finished_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["run_business_logic"]["id"])
            .values(
                task_state=TaskState.RUNNING.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                attempt_count=job_items.c.attempt_count + 1,
                lease_owner=job_id,
                lease_expires_at=lease_expires_at,
                heartbeat_at=now,
                last_error=None,
                updated_at=now,
            )
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                current_job_item_id=item_map["run_business_logic"]["id"],
                updated_at=now,
            )
        )
        return ClassificationTaskRunningClaim(
            acquired=True,
            job=_row_to_job_record(_load_task_job_row(connection, job_id=job_id)),
        )


def mark_classification_task_succeeded(
    job_id: str,
    *,
    verification_status: VerificationStatus | str,
    summary_message: str,
    reason_code: str | None,
    reason_codes: tuple[str, ...] | None = None,
) -> ClassificationTaskJobRecord:
    status_value = VerificationStatus(verification_status)
    if status_value is VerificationStatus.PASS:
        notification_event_type = "completed"
        audit_action = "job.succeeded"
    elif status_value is VerificationStatus.WARN:
        notification_event_type = "completed_with_warning"
        audit_action = "job.succeeded_with_warning"
    else:
        notification_event_type = "failed"
        audit_action = "job.succeeded_checker_failed"
    return _finalize_classification_task(
        job_id=job_id,
        task_state=TaskState.SUCCEEDED,
        verification_status=status_value,
        summary_message=summary_message,
        failure_reason=None,
        reason_code=reason_code,
        reason_codes=reason_codes,
        notification_event_type=notification_event_type,
        audit_action=audit_action,
        record_checker_result=True,
    )


def mark_classification_task_failed(
    job_id: str,
    *,
    summary_message: str,
    failure_reason: str,
) -> ClassificationTaskJobRecord:
    return _finalize_classification_task(
        job_id=job_id,
        task_state=TaskState.FAILED,
        verification_status=VerificationStatus.FAIL,
        summary_message=summary_message,
        failure_reason=failure_reason,
        reason_code=failure_reason,
        reason_codes=(failure_reason,),
        notification_event_type="failed",
        audit_action="job.failed",
        record_checker_result=False,
    )


def current_classification_task_message_version(job_id: str) -> int:
    engine = get_engine()
    with engine.begin() as connection:
        return latest_task_message_version(connection, job_id)


def _finalize_classification_task(
    *,
    job_id: str,
    task_state: TaskState,
    verification_status: VerificationStatus,
    summary_message: str,
    failure_reason: str | None,
    reason_code: str | None,
    reason_codes: tuple[str, ...] | None,
    notification_event_type: str,
    audit_action: str,
    record_checker_result: bool,
) -> ClassificationTaskJobRecord:
    engine = get_engine()
    now = _utc_now()
    with engine.begin() as connection:
        current_job = _load_task_job_row(connection, job_id=job_id)
        current_task_state = TaskState(str(current_job["task_state"]))
        if current_task_state in _TERMINAL_TASK_STATES:
            return _row_to_job_record(current_job)

        item_map = _load_job_item_map(connection, job_id)
        business_task_state = (
            TaskState.SUCCEEDED if task_state is TaskState.SUCCEEDED else TaskState.FAILED
        )
        checker_task_state = (
            TaskState.SUCCEEDED if task_state is TaskState.SUCCEEDED else TaskState.FAILED
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["run_business_logic"]["id"])
            .values(
                task_state=business_task_state.value,
                finished_at=now,
                last_error=failure_reason,
                updated_at=now,
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["run_checker"]["id"])
            .values(
                task_state=checker_task_state.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                finished_at=now,
                last_error=failure_reason,
                updated_at=now,
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["publish_notification"]["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                finished_at=now,
                updated_at=now,
            )
        )

        # Checker FAIL 仍然是 `task_state=succeeded`，因为业务 service 已经
        # 跑完并写入正式结果；只有 runtime exception 才写 `task_state=failed` 和
        # failure_reason。这个状态拆分是前端和下游区分“执行成功”和“结果可信”的边界。
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                task_state=task_state.value,
                verification_status=verification_status.value,
                current_job_item_id=item_map["publish_notification"]["id"],
                latest_message=summary_message,
                failure_reason=failure_reason,
                dedupe_key=_final_dedupe_key_for_task(
                    current_job=current_job,
                    task_state=task_state,
                    job_id=job_id,
                ),
                finished_at=now,
                updated_at=now,
            )
        )
        if record_checker_result:
            _record_classification_job_check_result(
                connection,
                job_id=job_id,
                job_type=str(current_job["job_type"]),
                verification_status=verification_status,
                summary_message=summary_message,
                reason_codes=_resolved_checker_reason_codes(
                    reason_code=reason_code,
                    reason_codes=reason_codes,
                ),
                checked_at=now,
            )
        refreshed_job = _load_task_job_row(connection, job_id=job_id)
        _insert_notification(
            connection,
            job_id=job_id,
            job_type=str(refreshed_job["job_type"]),
            company_id=str(refreshed_job["company_id"]),
            recipient_id=str(refreshed_job["initiator_id"]),
            channel=Channel(str(refreshed_job["source_channel"])),
            event_type=notification_event_type,
            task_state=task_state,
            business_ref_type=str(refreshed_job["business_ref_type"]),
            business_ref_id=str(refreshed_job["business_ref_id"]),
            summary=summary_message,
        )
        _insert_audit_log(
            connection,
            company_id=str(refreshed_job["company_id"]),
            actor_id=str(refreshed_job["initiator_id"]),
            actor_role=None,
            action=audit_action,
            object_type="job",
            object_id=job_id,
            request_source=_request_source_for_source_channel(
                SourceChannel(str(refreshed_job["source_channel"]))
            ),
            job_id=job_id,
            reason=reason_code,
            created_at=now,
        )
        return _row_to_job_record(refreshed_job)


def _record_classification_job_check_result(
    connection: Connection,
    *,
    job_id: str,
    job_type: str,
    verification_status: VerificationStatus,
    summary_message: str,
    reason_codes: tuple[str, ...],
    checked_at: datetime,
) -> None:
    checker_name, rule_version = _checker_identity_for_job_type(job_type)
    # 分类/对账 worker 的 runtime exception 不会进入这个 helper；
    # 这里只记录业务 service 已完成后由确定性 checker 给出的可交付性结论。
    # 这样恢复流程可用 `job_check_results` 回填验证状态，但不会把运行时失败伪装成
    # checker FAIL。
    record_current_version_job_check_result(
        connection,
        job_id=job_id,
        checker_name=checker_name,
        status=verification_status.value,
        reason_codes=reason_codes,
        summary=summary_message,
        details={
            "job_type": job_type,
            "reason_codes": list(reason_codes),
        },
        rule_version=rule_version,
        checked_at=checked_at,
    )


def _checker_identity_for_job_type(job_type: str) -> tuple[str, str]:
    if job_type == RECONCILIATION_JOB_TYPE:
        return RECONCILIATION_CHECKER_NAME, RECONCILIATION_CHECKER_RULE_VERSION
    return CLASSIFICATION_CHECKER_NAME, CLASSIFICATION_CHECKER_RULE_VERSION


def _resolved_checker_reason_codes(
    *,
    reason_code: str | None,
    reason_codes: tuple[str, ...] | None,
) -> tuple[str, ...]:
    if reason_codes is not None:
        return reason_codes
    if reason_code is None:
        return ()
    return (reason_code,)


def _insert_task_items(
    connection: Connection,
    *,
    job_id: str,
    item_ids: dict[str, str],
    now: datetime,
) -> None:
    connection.execute(
        job_items.insert(),
        [
            {
                "id": item_ids["prepare_input"],
                "job_id": job_id,
                "item_key": "prepare_input",
                "seq_no": 1,
                "task_state": TaskState.QUEUED.value,
                "job_version": 1,
                "max_attempts": 1,
                "retryable": False,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": item_ids["run_business_logic"],
                "job_id": job_id,
                "item_key": "run_business_logic",
                "seq_no": 2,
                "task_state": TaskState.PENDING.value,
                "job_version": 1,
                "max_attempts": 1,
                "retryable": False,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": item_ids["run_checker"],
                "job_id": job_id,
                "item_key": "run_checker",
                "seq_no": 3,
                "task_state": TaskState.PENDING.value,
                "job_version": 1,
                "max_attempts": 1,
                "retryable": False,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": item_ids["publish_notification"],
                "job_id": job_id,
                "item_key": "publish_notification",
                "seq_no": 4,
                "task_state": TaskState.PENDING.value,
                "job_version": 1,
                "max_attempts": 1,
                "retryable": False,
                "created_at": now,
                "updated_at": now,
            },
        ],
    )


def _load_task_job_row(connection: Connection, *, job_id: str) -> RowMapping:
    row = connection.execute(
        select(jobs).where(
            jobs.c.id == job_id,
            jobs.c.job_type.in_(_TASK_JOB_TYPES),
        )
    ).mappings().one_or_none()
    if row is None:
        raise ValueError(f"classification task not found for job_id={job_id}")
    return row


def _load_job_item_map(connection: Connection, job_id: str) -> dict[str, RowMapping]:
    rows = connection.execute(
        select(job_items).where(job_items.c.job_id == job_id)
    ).mappings().all()
    item_map = {str(row["item_key"]): row for row in rows}
    missing = [item_key for item_key in CLASSIFICATION_TASK_ITEM_KEYS if item_key not in item_map]
    if missing:
        raise ValueError(f"classification task items missing: {', '.join(missing)}")
    return item_map


def _row_to_job_record(row: RowMapping) -> ClassificationTaskJobRecord:
    return ClassificationTaskJobRecord(
        job_id=str(row["id"]),
        company_id=str(row["company_id"]),
        job_type=str(row["job_type"]),
        source_channel=SourceChannel(str(row["source_channel"])),
        initiator_id=str(row["initiator_id"]),
        business_ref_type=str(row["business_ref_type"]),
        business_ref_id=str(row["business_ref_id"]),
        task_state=TaskState(str(row["task_state"])),
        verification_status=VerificationStatus(str(row["verification_status"])),
        dedupe_key=str(row["dedupe_key"]),
        job_version=int(row["job_version"]),
        latest_message=str(row["latest_message"]) if row["latest_message"] is not None else None,
        failure_reason=str(row["failure_reason"]) if row["failure_reason"] is not None else None,
        current_job_item_id=(
            str(row["current_job_item_id"]) if row["current_job_item_id"] is not None else None
        ),
    )


def _insert_notification(
    connection: Connection,
    *,
    job_id: str,
    job_type: str,
    company_id: str,
    recipient_id: str,
    channel: Channel,
    event_type: str,
    task_state: TaskState,
    business_ref_type: str,
    business_ref_id: str,
    summary: str,
) -> None:
    # 分类/对账任务的通知字段较少，但同样必须走统一写入层；
    # 这样非 OCR 任务不会在 message_version、dedupe_key 或 log 顺序上形成
    # 与主任务系统不同的第二套消息实现。
    insert_task_notification(
        connection,
        job_id=job_id,
        company_id=company_id,
        recipient_id=recipient_id,
        channel=channel.value,
        event_type=event_type,
        job_type=job_type,
        task_state=task_state.value,
        object_type=business_ref_type,
        object_id=business_ref_id,
        summary=summary,
        required_actor_role=None,
        next_action=None,
        deeplink_url=_build_deeplink(job_id),
        deadline_at=None,
    )


def _insert_audit_log(
    connection: Connection,
    *,
    company_id: str,
    actor_id: str,
    actor_role: str | None,
    action: str,
    object_type: str,
    object_id: str,
    request_source: RequestSource,
    job_id: str | None,
    reason: str | None,
    created_at: datetime,
) -> None:
    connection.execute(
        audit_logs.insert().values(
            id=str(uuid4()),
            company_id=company_id,
            actor_id=actor_id,
            actor_role=actor_role,
            action=action,
            object_type=object_type,
            object_id=object_id,
            request_source=request_source.value,
            job_id=job_id,
            reason=reason,
            created_at=created_at,
        )
    )


def _build_terminal_dedupe_key(
    *,
    active_or_running_dedupe_key: str,
    task_state: TaskState,
    job_id: str,
) -> str:
    if active_or_running_dedupe_key.endswith(":active"):
        prefix = active_or_running_dedupe_key[: -len(":active")]
    else:
        prefix = active_or_running_dedupe_key
    terminal = f"{prefix}:{task_state.value}:{job_id}"
    if len(terminal) > 255:
        raise ValueError("terminal classification task dedupe key exceeds 255 characters")
    return terminal


def _final_dedupe_key_for_task(
    *,
    current_job: RowMapping,
    task_state: TaskState,
    job_id: str,
) -> str:
    # 公开 period/batch 任务在终态后释放 active dedupe key，允许用户主动重跑。
    # PRD09 source-intake 的语义不同：同一 source_file 的重复确认必须永远复用第一次
    # 下游 intake job。这里保留 source-intake 的 active key 到终态，让数据库唯一约束
    # 继续挡住“读到旧事务未提交、随后首个 job 已终态改写”的竞态窗口。
    current_dedupe_key = str(current_job["dedupe_key"])
    if str(current_job["business_ref_type"]) in {
        CLASSIFICATION_SOURCE_BUSINESS_REF_TYPE,
        RECONCILIATION_SOURCE_BUSINESS_REF_TYPE,
    }:
        return current_dedupe_key
    return _build_terminal_dedupe_key(
        active_or_running_dedupe_key=current_dedupe_key,
        task_state=task_state,
        job_id=job_id,
    )


def _terminal_dedupe_prefix(active_dedupe_key: str) -> str:
    if active_dedupe_key.endswith(_ACTIVE_SUFFIX):
        return active_dedupe_key[: -len(_ACTIVE_SUFFIX)] + ":"
    return f"{active_dedupe_key}:"


def _len_prefixed_value(value: str) -> str:
    return f"{len(value)}:{value}"


def _assert_active_and_terminal_dedupe_lengths(active_dedupe_key: str) -> None:
    terminal_candidate = (
        f"{_terminal_dedupe_prefix(active_dedupe_key)}succeeded:"
        f"00000000-0000-0000-0000-000000000000"
    )
    if len(active_dedupe_key) > 255 or len(terminal_candidate) > 255:
        raise ValueError("source intake dedupe key exceeds 255 characters")


def _build_deeplink(job_id: str) -> str:
    return f"/tasks/{job_id}"


def _request_source_for_source_channel(source_channel: SourceChannel) -> RequestSource:
    return _REQUEST_SOURCE_BY_SOURCE_CHANNEL[source_channel]


def _utc_now() -> datetime:
    return datetime.now(UTC)
