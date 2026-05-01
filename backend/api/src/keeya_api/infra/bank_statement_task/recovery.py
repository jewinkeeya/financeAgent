from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.job_recovery import (
    JobRecoveryInput,
    JobRecoveryOutcome,
    recover_job,
)
from keeya_domain import TaskState, VerificationStatus
from migrations.schema import job_items, transactions

from .tables import bank_statement_parse_records
from .value_helpers import _as_utc_datetime, _mapping_value

BankStatementRecoveryBranch = Literal[
    "pickup",
    "requeue",
    "fail",
    "finalize",
    "surface_user_action",
    "skip",
]


@dataclass(frozen=True, slots=True)
class BankStatementRecoveryDecision:
    branch: BankStatementRecoveryBranch
    recovery_input: JobRecoveryInput
    recovery_outcome: JobRecoveryOutcome
    current_item: dict[str, Any] | None
    reason: str | None = None


def build_bank_statement_recovery_input(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    current_item: RowMapping | dict[str, Any] | None,
) -> JobRecoveryInput:
    """把银行流水运行时事实收口成共享恢复输入。

    中文说明：
    - 这个 helper 是银行流水 runtime 与共享 `recover_job` 的唯一适配点；
      它只采集当前 job、当前 item、正式业务结果和 blocker 是否仍有效这些事实，
      不直接修改数据库，也不补发通知或创建 work_item。
    - `business_result_written` 严格以 `formal_result=persisted` 加同
      company/source_file 的 `transactions` 实表存在为准，避免把 parser/checker
      临时 JSON 当作正式财务结果。
    - `user_action_materialized` 对银行流水恢复保持 False；当前阶段只允许
      surface 现存 run_checker blocker，不通过 restart recovery 自动消费或复活动作。
    """

    return JobRecoveryInput(
        job_id=str(job_row["id"]),
        job_version=int(job_row["job_version"]),
        dedupe_key=str(job_row["dedupe_key"] or ""),
        state=TaskState(job_row["task_state"]).value,
        lease_expires_at=_item_datetime(current_item, "lease_expires_at"),
        heartbeat_at=_item_datetime(current_item, "heartbeat_at"),
        business_result_written=_has_persisted_bank_statement_result(
            connection,
            job_row=job_row,
        ),
        user_action_materialized=False,
        blocked_item_is_current=_is_current_run_checker_blocker(
            job_row=job_row,
            current_item=current_item,
        ),
    )


def build_job_recovery_input(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    current_item: RowMapping | dict[str, Any] | None,
) -> JobRecoveryInput:
    # 中文说明：保留任务卡要求的通用命名入口，实际实现委托给带银行流水前缀的
    # helper。这样外部测试或后续同模块调用可以按 `build_job_recovery_input`
    # 查找恢复输入构造点，同时不把该函数误声明成跨 job_type 的共享契约。
    return build_bank_statement_recovery_input(
        connection,
        job_row=job_row,
        current_item=current_item,
    )


def resolve_bank_statement_recovery_branch(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
    now: datetime,
) -> BankStatementRecoveryDecision:
    """消费共享恢复决策并映射为银行流水 runtime 分支。

    中文说明：
    - 共享 `recover_job` 只产出通用 decision 名称；银行流水 worker 入口仍需要
      `pickup/requeue/fail/finalize/surface_user_action/skip` 这些业务分支来决定是否
      返回任务、重排队、收敛终态或保持待办。
    - retry budget 计算沿用旧 runtime 的 job/item attempt_count 与 max_attempts
      口径；这里只改变入口从手写 lease if/else 改为共享恢复决策。
    - `requires_user_action` 只 surface 当前 job_version 的 `run_checker` blocker。
      旧版本 blocker fail-closed 为 skip，不能刷新旧 action token 或复活旧 work_item。
    """

    task_state = TaskState(job_row["task_state"])
    item_map = _load_bank_statement_item_map(connection, str(job_row["id"]))
    current_item = _current_item_for_recovery(job_row=job_row, item_map=item_map)
    recovery_input = build_bank_statement_recovery_input(
        connection,
        job_row=job_row,
        current_item=current_item,
    )
    recovery_outcome = recover_job(recovery_input, now=now)

    if recovery_outcome.decision == "converge_succeeded":
        branch: BankStatementRecoveryBranch = "finalize"
        return BankStatementRecoveryDecision(
            branch=branch,
            recovery_input=recovery_input,
            recovery_outcome=recovery_outcome,
            current_item=current_item,
        )

    if task_state is TaskState.QUEUED:
        branch = "pickup" if recovery_outcome.decision == "requeue_keep_identity" else "skip"
        return BankStatementRecoveryDecision(
            branch=branch,
            recovery_input=recovery_input,
            recovery_outcome=recovery_outcome,
            current_item=current_item,
        )

    if task_state is TaskState.RUNNING:
        if current_item is None or recovery_outcome.decision == "resume_running":
            return BankStatementRecoveryDecision(
                branch="skip",
                recovery_input=recovery_input,
                recovery_outcome=recovery_outcome,
                current_item=current_item,
            )
        if recovery_outcome.decision == "requeue_keep_identity":
            if _retry_budget_exhausted(job_row=job_row, current_item=current_item):
                return BankStatementRecoveryDecision(
                    branch="fail",
                    recovery_input=recovery_input,
                    recovery_outcome=recovery_outcome,
                    current_item=current_item,
                    reason="lease_expired",
                )
            return BankStatementRecoveryDecision(
                branch="requeue",
                recovery_input=recovery_input,
                recovery_outcome=recovery_outcome,
                current_item=current_item,
                reason="lease_expired",
            )

    if task_state is TaskState.REQUIRES_USER_ACTION:
        branch = (
            "surface_user_action"
            if _is_current_run_checker_blocker(job_row=job_row, current_item=current_item)
            else "skip"
        )
        return BankStatementRecoveryDecision(
            branch=branch,
            recovery_input=recovery_input,
            recovery_outcome=recovery_outcome,
            current_item=current_item,
        )

    return BankStatementRecoveryDecision(
        branch="skip",
        recovery_input=recovery_input,
        recovery_outcome=recovery_outcome,
        current_item=current_item,
    )


def resolved_verification_status_for_recovered_result(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
) -> VerificationStatus:
    """为已落库的恢复收敛选择验证状态。

    中文说明：
    - 正常处理路径会把 checker 的 `verification_status` 写进 parse record；
      恢复时优先复用这个状态，避免把 WARN 业务结果错误收口成 PASS。
    - 历史数据如果缺少 checker 状态，则保留 job 上已有非 pending 状态；仍然缺失
      时才降级为 PASS，因为 `business_result_written=True` 已经证明 transactions
      正式落表。该降级只影响任务终态元数据，不重写交易内容或 PRD09 intake。
    """

    record_row = _load_parse_record(connection, job_row=job_row)
    checker_payload = _mapping_value(record_row["checker_json"]) if record_row is not None else {}
    for key in ("verification_status", "status"):
        raw_status = checker_payload.get(key)
        if raw_status in {status.value for status in VerificationStatus}:
            return VerificationStatus(str(raw_status))

    current_status = VerificationStatus(job_row["verification_status"])
    if current_status is not VerificationStatus.PENDING:
        return current_status
    return VerificationStatus.PASS


def _has_persisted_bank_statement_result(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
) -> bool:
    record_row = _load_parse_record(connection, job_row=job_row)
    if record_row is None:
        return False

    checker_payload = _mapping_value(record_row["checker_json"])
    formal_result = checker_payload.get("formal_result")
    if not isinstance(formal_result, Mapping) or formal_result.get("status") != "persisted":
        return False

    transaction_ids = _formal_result_transaction_ids(formal_result)
    if not transaction_ids:
        return False

    matching_count = connection.execute(
        select(func.count()).select_from(transactions).where(
            transactions.c.company_id == job_row["company_id"],
            transactions.c.source_file_id == job_row["business_ref_id"],
            transactions.c.id.in_(transaction_ids),
        )
    ).scalar_one()
    return int(matching_count) == len(set(transaction_ids))


def _formal_result_transaction_ids(formal_result: Mapping[Any, Any]) -> list[str]:
    raw_ids = formal_result.get("transaction_ids")
    if not isinstance(raw_ids, list):
        return []
    transaction_ids = [str(raw_id) for raw_id in raw_ids if str(raw_id) != ""]
    return list(dict.fromkeys(transaction_ids))


def _load_parse_record(
    connection: Connection,
    *,
    job_row: RowMapping | dict[str, Any],
) -> RowMapping | None:
    return (
        connection.execute(
            select(bank_statement_parse_records).where(
                bank_statement_parse_records.c.company_id == job_row["company_id"],
                bank_statement_parse_records.c.source_file_id == job_row["business_ref_id"],
                bank_statement_parse_records.c.job_id == job_row["id"],
            )
        )
        .mappings()
        .one_or_none()
    )


def _load_bank_statement_item_map(
    connection: Connection,
    job_id: str,
) -> dict[str, dict[str, Any]]:
    rows = connection.execute(select(job_items).where(job_items.c.job_id == job_id)).mappings()
    return {str(row["item_key"]): dict(row) for row in rows}


def _current_item_for_recovery(
    *,
    job_row: RowMapping | dict[str, Any],
    item_map: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    task_state = TaskState(job_row["task_state"])
    if task_state is TaskState.RUNNING:
        return item_map.get("parse_statement")
    if task_state is TaskState.REQUIRES_USER_ACTION:
        return item_map.get("run_checker")
    current_item_id = job_row.get("current_job_item_id")
    if current_item_id is None:
        return None
    for item in item_map.values():
        if str(item["id"]) == str(current_item_id):
            return item
    return None


def _is_current_run_checker_blocker(
    *,
    job_row: RowMapping | dict[str, Any],
    current_item: RowMapping | dict[str, Any] | None,
) -> bool:
    if current_item is None or job_row.get("current_job_item_id") is None:
        return False
    return (
        str(current_item.get("item_key")) == "run_checker"
        and str(job_row["current_job_item_id"]) == str(current_item["id"])
        and int(current_item["job_version"]) == int(job_row["job_version"])
    )


def _retry_budget_exhausted(
    *,
    job_row: RowMapping | dict[str, Any],
    current_item: RowMapping | dict[str, Any],
) -> bool:
    if int(job_row.get("attempt_count", 0)) >= int(job_row.get("max_attempts", 3)):
        return True
    return int(current_item.get("attempt_count", 0)) >= int(current_item.get("max_attempts", 3))


def _item_datetime(
    current_item: RowMapping | dict[str, Any] | None,
    key: str,
) -> datetime | None:
    if current_item is None or current_item.get(key) is None:
        return None
    return _as_utc_datetime(current_item[key])
