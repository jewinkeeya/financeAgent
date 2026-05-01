from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import (
    select,
)
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.infra.database import get_engine
from keeya_domain import (
    RequiredActionType,
    TaskState,
    VerificationStatus,
)
from migrations.schema import (
    jobs,
    work_items,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    BANK_STATEMENT_JOB_TYPE,
    BankStatementTaskNotFoundError,
    BankStatementTaskSummary,
)
from .storage import (
    _ensure_candidate_table,
    _load_job_item_map,
    _load_record_row,
)
from .summary_utils import (
    _candidate_rows_from_record,
    _candidate_snapshot_hash_from_record,
)
from .tables import (
    bank_statement_parse_records,
)
from .value_helpers import (
    _isoformat,
    _latest_message_version,
)


def load_bank_statement_source_snapshot(
    *,
    company_id: str,
    source_file_id: str,
) -> dict[str, object] | None:
    engine = get_engine()
    with engine.begin() as connection:
        record_row = _load_record_row(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
        )
        if record_row is None:
            return None
        source_file_json = record_row["source_file_json"]
        if not isinstance(source_file_json, Mapping):
            return None
        return {str(key): value for key, value in dict(source_file_json).items()}


def get_bank_statement_task_summary(*, company_id: str, job_id: str) -> BankStatementTaskSummary:
    engine = get_engine()
    with engine.begin() as connection:
        job_row = connection.execute(
            select(jobs).where(
                jobs.c.company_id == company_id,
                jobs.c.id == job_id,
                jobs.c.job_type == BANK_STATEMENT_JOB_TYPE,
            )
        ).mappings().one_or_none()
        if job_row is None:
            raise BankStatementTaskNotFoundError(
                f"bank statement task not found for company_id={company_id} job_id={job_id}"
            )
        return _build_bank_statement_task_summary(connection, job_row)


def count_bank_statement_candidate_records(*, company_id: str, source_file_id: str) -> int:
    engine = get_engine()
    with engine.begin() as connection:
        _ensure_candidate_table(connection)
        rows = connection.execute(
            select(bank_statement_parse_records).where(
                bank_statement_parse_records.c.company_id == company_id,
                bank_statement_parse_records.c.source_file_id == source_file_id,
            )
        ).mappings().all()
        return sum(
            1
            for row in rows
            if _candidate_rows_from_record(row)
        )


def _build_bank_statement_task_summary(
    connection: Connection,
    job_row: RowMapping | dict[str, Any],
) -> BankStatementTaskSummary:
    job_id = str(job_row["id"])
    record_row = _load_record_row(
        connection,
        company_id=str(job_row["company_id"]),
        source_file_id=str(job_row["business_ref_id"]),
    )
    open_work_item = connection.execute(
        select(work_items).where(
            work_items.c.job_id == job_id,
            work_items.c.closed_at.is_(None),
        )
    ).mappings().one_or_none()
    item_map = _load_job_item_map(connection, job_id)
    checker_item = item_map["run_checker"]
    required_action_value: str | None = None
    if open_work_item is not None:
        # AI 编辑注释：Verifier 不可用的 Pending work_item 是 tokenless 只读事项，
        # required_action_type 合法为空；这里不能把 None 字符串化后再反查 enum。
        raw_required_action = open_work_item.get("required_action_type")
        if raw_required_action is not None and str(raw_required_action):
            required_action_value = str(raw_required_action)
    elif checker_item.get("blocked_action_type") is not None:
        required_action_value = str(checker_item["blocked_action_type"])

    action_token: str | None = None
    action_expires_at: str | None = None
    if TaskState(job_row["task_state"]) is TaskState.REQUIRES_USER_ACTION:
        if checker_item.get("action_token") is not None:
            action_token = str(checker_item["action_token"])
        if checker_item.get("action_expires_at") is not None:
            action_expires_at = _isoformat(checker_item["action_expires_at"])

    object_version = _candidate_snapshot_hash_from_record(record_row)
    return BankStatementTaskSummary(
        job_id=job_id,
        job_type=str(job_row["job_type"]),
        task_state=TaskState(job_row["task_state"]),
        verification_status=VerificationStatus(job_row["verification_status"]),
        required_action_type=(
            RequiredActionType(required_action_value)
            if required_action_value is not None
            else None
        ),
        business_ref_type=str(job_row["business_ref_type"]),
        business_ref_id=str(job_row["business_ref_id"]),
        job_version=int(job_row["job_version"]),
        message_version=_latest_message_version(connection, job_id),
        action_token=action_token,
        action_expires_at=action_expires_at,
        object_version=object_version,
        latest_message=str(job_row["latest_message"]) if job_row["latest_message"] else None,
    )
