from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import datetime

from sqlalchemy import (
    select,
    update,
)
from sqlalchemy.engine import Connection, RowMapping

from keeya_domain import (
    Channel,
    TaskState,
    VerificationStatus,
)
from keeya_domain.shared import SourceChannel
from migrations.schema import (
    job_items,
    jobs,
    source_files,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    _TERMINAL_TASK_STATES,
    BANK_STATEMENT_BUSINESS_REF_TYPE,
    BANK_STATEMENT_JOB_TYPE,
    BankStatementConflictError,
    BankStatementJobRecord,
    BankStatementSourceFileNotFoundError,
    BankStatementSubmission,
)
from .persistence import (
    _upsert_submission_record,
)
from .storage import (
    _insert_notification,
    _load_job_item_map,
    _load_job_row,
    _load_record_row,
)
from .summary_utils import (
    _bound_bank_account_id,
)
from .value_helpers import (
    _build_checksum_job_dedupe_key,
    _build_deeplink,
    _utc_now,
)

_CHECKSUM_ACTIVE_TASK_STATES = frozenset(
    {
        TaskState.PENDING,
        TaskState.QUEUED,
        TaskState.RUNNING,
    }
)
_CHECKSUM_REUSABLE_TASK_STATES = frozenset(
    {
        *_CHECKSUM_ACTIVE_TASK_STATES,
        TaskState.REQUIRES_USER_ACTION,
    }
)
_CHECKSUM_BLOCKING_TASK_STATES = frozenset(
    {
        *_CHECKSUM_REUSABLE_TASK_STATES,
        TaskState.SUCCEEDED,
    }
)
_REDISPATCHABLE_CHECKSUM_STATES = frozenset(
    {
        TaskState.FAILED,
        TaskState.CANCELLED,
        TaskState.EXPIRED,
    }
)


def _ensure_source_file_exists(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
) -> None:
    _load_source_file_row(
        connection,
        company_id=company_id,
        source_file_id=source_file_id,
    )


def _load_source_file_row(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
) -> RowMapping:
    row = connection.execute(
        select(source_files).where(
            source_files.c.company_id == company_id,
            source_files.c.id == source_file_id,
        )
    ).mappings().one_or_none()
    if row is None:
        raise BankStatementSourceFileNotFoundError(
            f"source file not found for company_id={company_id} source_file_id={source_file_id}"
        )
    return row


def _reuse_existing_bank_statement_checksum_job(
    connection: Connection,
    *,
    existing_job: RowMapping,
    source_file_id: str,
    resolved_bank_account_id: str,
    source_channel: SourceChannel,
    initiator_id: str,
    source_file_snapshot: Mapping[str, object] | None,
) -> BankStatementSubmission:
    # checksum canonical job 可能来自正常顺序 lookup，也可能来自
    # 唯一键竞态后的 reload。两条路径必须共享同一套 bank_account 绑定校验和
    # same-source record refresh 逻辑，避免并发恢复分支绕开旧任务兼容约束。
    existing_record = _load_record_row(
        connection,
        company_id=str(existing_job["company_id"]),
        source_file_id=str(existing_job["business_ref_id"]),
    )
    existing_bound_bank_account_id = _bound_bank_account_id(existing_record)
    if (
        existing_bound_bank_account_id is not None
        and existing_bound_bank_account_id != resolved_bank_account_id
    ):
        raise BankStatementConflictError(
            reason_code="bank_account_conflict",
            job_id=str(existing_job["id"]),
            bound_bank_account_id=existing_bound_bank_account_id,
        )
    if str(existing_job["business_ref_id"]) == source_file_id:
        _upsert_submission_record(
            connection,
            company_id=str(existing_job["company_id"]),
            source_file_id=source_file_id,
            bank_account_id=resolved_bank_account_id,
            source_channel=source_channel,
            initiator_id=initiator_id,
            job_id=str(existing_job["id"]),
            source_file_snapshot=source_file_snapshot,
            now=_utc_now(),
        )
    return BankStatementSubmission(
        job_id=str(existing_job["id"]),
        task_state=TaskState(existing_job["task_state"]),
        is_new=False,
    )


def _load_bank_statement_job_by_checksum(
    connection: Connection,
    *,
    company_id: str,
    checksum: str,
) -> RowMapping | None:
    # 该既有 helper 保持签名不变，但语义收敛为“当前仍占用
    # checksum 幂等边界的 reusable/succeeded job”。failed/cancelled/expired
    # 历史不再用于阻断用户重新派单。
    return _load_bank_statement_job_by_checksum_for_duplicate_decision(
        connection,
        company_id=company_id,
        checksum=checksum,
        active_or_succeeded_only=True,
    )


def _load_bank_statement_job_by_checksum_for_duplicate_decision(
    connection: Connection,
    *,
    company_id: str,
    checksum: str,
    active_or_succeeded_only: bool = False,
) -> RowMapping | None:
    statement = (
        select(jobs)
        .join(source_files, jobs.c.business_ref_id == source_files.c.id)
        .where(
            jobs.c.company_id == company_id,
            jobs.c.job_type == BANK_STATEMENT_JOB_TYPE,
            source_files.c.company_id == company_id,
            source_files.c.checksum == checksum,
        )
    )
    if active_or_succeeded_only:
        statement = statement.where(
            jobs.c.task_state.in_([state.value for state in _CHECKSUM_BLOCKING_TASK_STATES])
        )
    return (
        connection.execute(statement.order_by(jobs.c.created_at.desc(), jobs.c.id.desc()))
        .mappings()
        .first()
    )


def _load_succeeded_bank_statement_job_by_checksum(
    connection: Connection,
    *,
    company_id: str,
    checksum: str,
) -> RowMapping | None:
    return _load_bank_statement_job_by_checksum_by_states(
        connection,
        company_id=company_id,
        checksum=checksum,
        states=frozenset({TaskState.SUCCEEDED}),
    )


def _load_active_bank_statement_job_by_checksum(
    connection: Connection,
    *,
    company_id: str,
    checksum: str,
) -> RowMapping | None:
    return _load_bank_statement_job_by_checksum_by_states(
        connection,
        company_id=company_id,
        checksum=checksum,
        states=_CHECKSUM_ACTIVE_TASK_STATES,
    )


def _load_reusable_bank_statement_job_by_checksum(
    connection: Connection,
    *,
    company_id: str,
    checksum: str,
) -> RowMapping | None:
    return _load_bank_statement_job_by_checksum_by_states(
        connection,
        company_id=company_id,
        checksum=checksum,
        states=_CHECKSUM_REUSABLE_TASK_STATES,
    )


def _load_bank_statement_job_by_checksum_by_states(
    connection: Connection,
    *,
    company_id: str,
    checksum: str,
    states: frozenset[TaskState],
) -> RowMapping | None:
    return (
        connection.execute(
            select(jobs)
            .join(source_files, jobs.c.business_ref_id == source_files.c.id)
            .where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == BANK_STATEMENT_JOB_TYPE,
                jobs.c.task_state.in_([state.value for state in states]),
                source_files.c.company_id == company_id,
                source_files.c.checksum == checksum,
            )
            .order_by(jobs.c.created_at.desc(), jobs.c.id.desc())
        )
        .mappings()
        .first()
    )


def _load_canonical_bank_statement_job_by_checksum(
    connection: Connection,
    *,
    company_id: str,
    checksum: str,
) -> RowMapping | None:
    return (
        connection.execute(
            select(jobs)
            .join(source_files, jobs.c.business_ref_id == source_files.c.id)
            .where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == BANK_STATEMENT_JOB_TYPE,
                jobs.c.dedupe_key == _build_checksum_job_dedupe_key(checksum),
                source_files.c.company_id == company_id,
                source_files.c.checksum == checksum,
            )
            .order_by(jobs.c.created_at.desc(), jobs.c.id.desc())
        )
        .mappings()
        .first()
    )


def _load_redispatchable_canonical_bank_statement_job_by_checksum(
    connection: Connection,
    *,
    company_id: str,
    checksum: str,
) -> RowMapping | None:
    return (
        connection.execute(
            select(jobs)
            .join(source_files, jobs.c.business_ref_id == source_files.c.id)
            .where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == BANK_STATEMENT_JOB_TYPE,
                jobs.c.dedupe_key == _build_checksum_job_dedupe_key(checksum),
                jobs.c.task_state.in_([state.value for state in _REDISPATCHABLE_CHECKSUM_STATES]),
                source_files.c.company_id == company_id,
                source_files.c.checksum == checksum,
            )
            .order_by(jobs.c.created_at.desc(), jobs.c.id.desc())
        )
        .mappings()
        .first()
    )


def _retire_redispatchable_bank_statement_checksum_job(
    connection: Connection,
    *,
    company_id: str,
    checksum: str,
    now: datetime,
) -> RowMapping | None:
    redispatchable_job = _load_redispatchable_canonical_bank_statement_job_by_checksum(
        connection,
        company_id=company_id,
        checksum=checksum,
    )
    if redispatchable_job is None:
        return None

    # 只释放 failed/cancelled/expired 终态失败/失效历史的 checksum
    # canonical key，不改变旧任务状态、job_version、action token 或 work_item。
    values: dict[str, object] = {
        "dedupe_key": _build_retired_checksum_job_dedupe_key(
            checksum=checksum,
            job_id=str(redispatchable_job["id"]),
        ),
        "updated_at": now,
    }

    result = connection.execute(
        update(jobs)
        .where(
            jobs.c.id == redispatchable_job["id"],
            jobs.c.company_id == company_id,
            jobs.c.job_type == BANK_STATEMENT_JOB_TYPE,
            jobs.c.business_ref_id.in_(
                select(source_files.c.id).where(
                    source_files.c.company_id == company_id,
                    source_files.c.checksum == checksum,
                )
            ),
            jobs.c.dedupe_key == _build_checksum_job_dedupe_key(checksum),
            jobs.c.task_state.in_([state.value for state in _REDISPATCHABLE_CHECKSUM_STATES]),
        )
        .values(**values)
    )
    if result.rowcount != 1:
        return None
    return (
        connection.execute(select(jobs).where(jobs.c.id == redispatchable_job["id"]))
        .mappings()
        .one()
    )


def _build_retired_checksum_job_dedupe_key(*, checksum: str, job_id: str) -> str:
    canonical_key = _build_checksum_job_dedupe_key(checksum)
    retired_key = f"{canonical_key}:terminal_failure:{job_id}"
    if len(retired_key) <= 255:
        return retired_key
    checksum_digest = hashlib.sha256(checksum.encode("utf-8")).hexdigest()[:32]
    return f"{BANK_STATEMENT_JOB_TYPE}:checksum:{checksum_digest}:terminal_failure:{job_id}"


def _load_terminal_bank_statement_job_by_checksum(
    connection: Connection,
    *,
    company_id: str,
    checksum: str,
) -> RowMapping | None:
    return (
        connection.execute(
            select(jobs)
            .join(source_files, jobs.c.business_ref_id == source_files.c.id)
            .where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == BANK_STATEMENT_JOB_TYPE,
                jobs.c.task_state == TaskState.SUCCEEDED.value,
                source_files.c.company_id == company_id,
                source_files.c.checksum == checksum,
            )
            .order_by(jobs.c.created_at.asc(), jobs.c.id.asc())
        )
        .mappings()
        .first()
    )


def _is_bank_statement_checksum_canonical_owner(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    job_id: str,
) -> bool:
    source_file_row = _load_source_file_row(
        connection,
        company_id=company_id,
        source_file_id=source_file_id,
    )
    checksum = str(source_file_row["checksum"])
    succeeded_job = _load_succeeded_bank_statement_job_by_checksum(
        connection,
        company_id=company_id,
        checksum=checksum,
    )
    if succeeded_job is not None:
        return str(succeeded_job["id"]) == job_id

    active_job = _load_active_bank_statement_job_by_checksum(
        connection,
        company_id=company_id,
        checksum=checksum,
    )
    if active_job is not None:
        return str(active_job["id"]) == job_id

    canonical_job = _load_canonical_bank_statement_job_by_checksum(
        connection,
        company_id=company_id,
        checksum=checksum,
    )
    if canonical_job is None:
        return True
    if str(canonical_job["id"]) == job_id:
        return True
    if TaskState(canonical_job["task_state"]) in _REDISPATCHABLE_CHECKSUM_STATES:
        return False
    return False


def _fail_bank_statement_job_in_transaction(
    connection: Connection,
    *,
    job: BankStatementJobRecord,
    reason: str,
    now: datetime,
) -> RowMapping:
    # worker 已经拿到 later job 时，不能抛异常再让外层按普通失败二次写入。
    # 这里在当前事务内收口到 failed，并只写 failed notification；不写 transactions、
    # formal_result 或 PRD09 intake，保证同 checksum 只有 canonical owner 能产生正式副作用。
    current_job = _load_job_row(connection, job.job_id)
    if TaskState(current_job["task_state"]) in _TERMINAL_TASK_STATES:
        return current_job
    item_map = _load_job_item_map(connection, job.job_id)
    parse_item = item_map.get("parse_statement")
    if parse_item is not None:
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
            required_actor_role=None,
            required_actor_ref=None,
            deadline_at=None,
            finished_at=now,
            updated_at=now,
        )
    )
    return _load_job_row(connection, job.job_id)
