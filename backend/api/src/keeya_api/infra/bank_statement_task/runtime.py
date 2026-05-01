from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import (
    func,
    select,
    update,
)
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.infra.database import get_engine
from keeya_domain import (
    Channel,
    TaskState,
    VerificationStatus,
)
from keeya_domain.shared import SourceChannel
from migrations.schema import (
    job_items,
    jobs,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    _TERMINAL_TASK_STATES,
    BANK_STATEMENT_BUSINESS_REF_TYPE,
    BANK_STATEMENT_JOB_TYPE,
    BANK_STATEMENT_LEASE_TTL_SECONDS,
    BANK_STATEMENT_REQUIRED_ROLE,
    BankStatementJobRecord,
)
from .recovery import (
    resolve_bank_statement_recovery_branch,
    resolved_verification_status_for_recovered_result,
)
from .storage import (
    _insert_audit_log,
    _insert_notification,
    _load_job_item_map,
    _load_job_row,
    _row_to_job_record,
)
from .value_helpers import (
    _build_deeplink,
    _request_source_for_source_channel,
    _utc_now,
)


def mark_bank_statement_job_running(job_id: str) -> BankStatementJobRecord:
    engine = get_engine()
    now = _utc_now()
    lease_expires_at = now + timedelta(seconds=BANK_STATEMENT_LEASE_TTL_SECONDS)
    with engine.begin() as connection:
        current_job = _load_job_row(connection, job_id)
        if TaskState(current_job["task_state"]) is not TaskState.QUEUED:
            return _row_to_job_record(current_job)

        item_map = _load_job_item_map(connection, job_id)
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["prepare_input"]["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                started_at=now,
                finished_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["parse_statement"]["id"])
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
                task_state=TaskState.RUNNING.value,
                latest_message="bank statement parsing",
                current_job_item_id=item_map["parse_statement"]["id"],
                attempt_count=jobs.c.attempt_count + 1,
                failure_reason=None,
                timeout_reason=None,
                started_at=func.coalesce(jobs.c.started_at, now),
                updated_at=now,
            )
        )
        return _row_to_job_record(_load_job_row(connection, job_id))


def mark_bank_statement_job_failed(
    job: BankStatementJobRecord,
    reason: str,
) -> BankStatementJobRecord:
    engine = get_engine()
    now = _utc_now()
    with engine.begin() as connection:
        current_job = _load_job_row(connection, job.job_id)
        if TaskState(current_job["task_state"]) in _TERMINAL_TASK_STATES:
            return _row_to_job_record(current_job)

        item_map = _load_job_item_map(connection, job.job_id)
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["parse_statement"]["id"])
            .values(
                task_state=TaskState.FAILED.value,
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=now,
                finished_at=now,
                last_error=reason,
                updated_at=now,
            )
        )
        _insert_notification(
            connection,
            job_id=job.job_id,
            company_id=job.company_id,
            recipient_id=job.initiator_id,
            channel=Channel(job.source_channel.value),
            event_type="failed",
            task_state=TaskState.FAILED,
            object_type=BANK_STATEMENT_BUSINESS_REF_TYPE,
            object_id=job.source_file_id,
            summary=reason,
            deeplink_url=_build_deeplink(job.job_id),
            deadline_at=None,
            next_action=None,
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job.job_id)
            .values(
                task_state=TaskState.FAILED.value,
                verification_status=VerificationStatus.FAIL.value,
                failure_reason=reason,
                latest_message=reason,
                finished_at=now,
                updated_at=now,
            )
        )
        return _row_to_job_record(_load_job_row(connection, job.job_id))


def get_next_queued_bank_statement_job(job_id: str | None = None) -> BankStatementJobRecord | None:
    engine = get_engine()
    with engine.begin() as connection:
        now = _utc_now()
        if job_id is not None:
            job_row = _load_job_row(connection, job_id)
            # 中文说明：worker 仍通过同一个 `get_next_queued_bank_statement_job(job_id)`
            # 入口 pickup 银行流水任务；这里把 restart recovery 的事实收集与通用
            # decision 交给 `bank_statement_task.recovery`，runtime 只消费分支并执行既有
            # SQL 状态收口。这样不改变 worker API、lease heartbeat 写入或 retry budget
            # 口径，也避免在重启恢复时绕过正式结果/当前 blocker 的可信边界。
            recovery_decision = resolve_bank_statement_recovery_branch(
                connection,
                job_row=job_row,
                now=now,
            )
            if recovery_decision.branch == "skip":
                return None
            if recovery_decision.branch == "surface_user_action":
                return None
            if recovery_decision.branch == "finalize":
                _finalize_recovered_business_result(
                    connection,
                    job_row=job_row,
                    now=now,
                )
                return None
            if recovery_decision.branch == "fail":
                parse_item = recovery_decision.current_item
                if parse_item is None:
                    return None
                _fail_expired_running_job(
                    connection,
                    job_row=job_row,
                    parse_item=parse_item,
                    reason=recovery_decision.reason or "lease_expired",
                    now=now,
                )
                return None
            if recovery_decision.branch == "requeue":
                parse_item = recovery_decision.current_item
                if parse_item is None:
                    return None
                _requeue_expired_running_job(
                    connection,
                    job_row=job_row,
                    parse_item=parse_item,
                    now=now,
                )

            refreshed_job = _load_job_row(connection, job_id)
            if TaskState(refreshed_job["task_state"]) is not TaskState.QUEUED:
                return None
            return _row_to_job_record(refreshed_job)

        queued_job = connection.execute(
            select(jobs)
            .where(
                jobs.c.job_type == BANK_STATEMENT_JOB_TYPE,
                jobs.c.task_state == TaskState.QUEUED.value,
            )
            .order_by(jobs.c.created_at)
        ).mappings().first()
        if queued_job is None:
            return None
        return _row_to_job_record(queued_job)


def _finalize_recovered_business_result(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    now: datetime,
) -> None:
    # 中文说明：部分成功恢复只收敛 job/job_items 的任务状态，前提是 recovery helper
    # 已经严格证明 `formal_result=persisted` 且 transactions 实表存在。这里不得调用
    # `_persist_transactions`、PRD09 intake 或 action success 路径，避免重启后产生重复
    # 正式流水、重复下游 job 或复活旧用户动作。
    item_map = _load_job_item_map(connection, str(job_row["id"]))
    verification_status = resolved_verification_status_for_recovered_result(
        connection,
        job_row=job_row,
    )
    for item_key in (
        "parse_statement",
        "run_checker",
        "persist_candidate",
        "publish_notification",
    ):
        item = item_map.get(item_key)
        if item is None:
            continue
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                blocked_action_type=None,
                action_token=None,
                action_expires_at=None,
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=None,
                last_error=None,
                finished_at=func.coalesce(job_items.c.finished_at, now),
                updated_at=now,
            )
        )
    publish_item = item_map.get("publish_notification")
    connection.execute(
        update(jobs)
        .where(jobs.c.id == job_row["id"])
        .values(
            task_state=TaskState.SUCCEEDED.value,
            verification_status=verification_status.value,
            current_job_item_id=(
                publish_item["id"] if publish_item is not None else job_row["current_job_item_id"]
            ),
            latest_message="bank statement parse task recovered from persisted result",
            required_actor_role=None,
            required_actor_ref=None,
            deadline_at=None,
            failure_reason=None,
            timeout_reason=None,
            finished_at=func.coalesce(jobs.c.finished_at, now),
            updated_at=now,
        )
    )


def _requeue_expired_running_job(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    parse_item: dict[str, Any],
    now: datetime,
) -> None:
    connection.execute(
        update(job_items)
        .where(job_items.c.id == parse_item["id"])
        .values(
            task_state=TaskState.QUEUED.value,
            lease_owner=None,
            lease_expires_at=None,
            heartbeat_at=None,
            last_error="lease_expired",
            finished_at=None,
            updated_at=now,
        )
    )
    connection.execute(
        update(jobs)
        .where(jobs.c.id == job_row["id"])
        .values(
            task_state=TaskState.QUEUED.value,
            latest_message="bank statement parse task accepted",
            current_job_item_id=parse_item["id"],
            updated_at=now,
        )
    )


def _fail_expired_running_job(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    parse_item: dict[str, Any],
    reason: str,
    now: datetime,
) -> None:
    connection.execute(
        update(job_items)
        .where(job_items.c.id == parse_item["id"])
        .values(
            task_state=TaskState.FAILED.value,
            lease_owner=None,
            lease_expires_at=None,
            heartbeat_at=now,
            finished_at=now,
            last_error=reason,
            updated_at=now,
        )
    )
    _insert_notification(
        connection,
        job_id=str(job_row["id"]),
        company_id=str(job_row["company_id"]),
        recipient_id=str(job_row["initiator_id"]),
        channel=Channel(job_row["source_channel"]),
        event_type="failed",
        task_state=TaskState.FAILED,
        object_type=BANK_STATEMENT_BUSINESS_REF_TYPE,
        object_id=str(job_row["business_ref_id"]),
        summary=reason,
        deeplink_url=_build_deeplink(str(job_row["id"])),
        deadline_at=None,
        next_action=None,
    )
    _insert_audit_log(
        connection,
        company_id=str(job_row["company_id"]),
        actor_id=str(job_row["initiator_id"]),
        actor_role=BANK_STATEMENT_REQUIRED_ROLE,
        action="job.failed",
        object_type="job",
        object_id=str(job_row["id"]),
        request_source=_request_source_for_source_channel(SourceChannel(job_row["source_channel"])),
        job_id=str(job_row["id"]),
        reason=reason,
        created_at=now,
    )
    connection.execute(
        update(jobs)
        .where(jobs.c.id == job_row["id"])
        .values(
            task_state=TaskState.FAILED.value,
            verification_status=VerificationStatus.FAIL.value,
            failure_reason=reason,
            timeout_reason=reason,
            latest_message=reason,
            finished_at=now,
            updated_at=now,
        )
    )
