from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy.engine import RowMapping

from keeya_api.application.job_recovery import (
    JobRecoveryInput,
    JobRecoveryOutcome,
    recover_job,
)
from keeya_api.infra.batch_attachment_store import (
    BATCH_ATTACHMENT_BUSINESS_REF_TYPE,
    BATCH_ATTACHMENT_JOB_TYPE,
    load_ocr_job_snapshot,
)
from keeya_domain import TaskState, VerificationStatus

BatchAttachmentRecoveryBranch = Literal["claim", "finalize", "fail", "skip"]
_ProjectedBatchItemStatus = Literal[
    "confirmed",
    "requires_user_action",
    "failed",
    "processing",
]


@dataclass(frozen=True, slots=True)
class BatchAttachmentRecoveryDecision:
    branch: BatchAttachmentRecoveryBranch
    recovery_input: JobRecoveryInput
    recovery_outcome: JobRecoveryOutcome
    current_item: dict[str, Any] | None
    reason: str | None = None


def build_batch_attachment_job_recovery_input(
    job_row: RowMapping | Mapping[str, Any],
    item_rows: Sequence[RowMapping | Mapping[str, Any]],
    *,
    now: datetime,
) -> JobRecoveryInput:
    """把 batch parent 的持久化事实收口为共享 `JobRecoveryInput`。

    中文说明：
    - 这个函数只读取 parent job、manifest item 和现有 child OCR snapshot；
      不写数据库、不调 OCR、不创建 work_item，也不生成新的业务结果。
    - `business_result_written` 的语义在 batch 场景下非常保守：只有 manifest
      已完整收口、每个文件都能由 child snapshot 或 manifest 结构化错误复核，
      且不是全失败批次时，才允许共享恢复逻辑返回 `converge_succeeded`。
    - batch parent 没有人工 action-token 恢复路径，因此
      `user_action_materialized` 固定为 False，避免 restart recovery 自动消费或复活
      人工介入状态。
    """

    item_list = [dict(row) for row in item_rows]
    current_item = _current_or_first_manifest_item(job_row=job_row, item_rows=item_list)
    return JobRecoveryInput(
        job_id=str(job_row["id"]),
        job_version=int(job_row["job_version"]),
        dedupe_key=str(job_row["dedupe_key"] or ""),
        state=TaskState(str(job_row["task_state"])).value,
        lease_expires_at=_recovery_lease_expires_at(
            job_row=job_row,
            current_item=current_item,
            now=now,
        ),
        heartbeat_at=_item_datetime(current_item, "heartbeat_at"),
        business_result_written=_has_persisted_batch_result(
            job_row=job_row,
            item_rows=item_list,
        ),
        user_action_materialized=False,
        blocked_item_is_current=_blocked_item_is_current(
            job_row=job_row,
            current_item=current_item,
        ),
    )


def build_job_recovery_input(
    job_row: RowMapping | Mapping[str, Any],
    item_rows: Sequence[RowMapping | Mapping[str, Any]],
    *,
    now: datetime,
) -> JobRecoveryInput:
    # 中文说明：保留和其他 job_type adapter 一致的 thin entrypoint，方便测试和
    # 代码检索统一查找 `build_job_recovery_input`，但实际语义仍限定在
    # batch_attachment_process 模块内，不声明为跨 job_type 的共享契约。
    return build_batch_attachment_job_recovery_input(job_row, item_rows, now=now)


def resolve_batch_attachment_recovery_branch(
    job_row: RowMapping | Mapping[str, Any],
    item_rows: Sequence[RowMapping | Mapping[str, Any]],
    *,
    now: datetime,
) -> BatchAttachmentRecoveryDecision:
    """把共享恢复 decision 映射为 batch runtime 可执行分支。

    中文说明：
    - `recover_job` 不知道 batch runtime 的 retry budget、manifest lease backoff
      或 parent summary helper；这里把通用 decision 翻译成 `claim/finalize/fail/skip`。
    - retry/backoff 计算只复用现有 parent/current item 计数字段，不在共享
      `job_recovery.py` 里新增 decision，也不修改 worker 后续 lease/heartbeat helper。
    - queued parent 上的 future manifest lease 是既有 retry backoff 门禁。这里仍先
      调用 `recover_job`，再在模块映射层保留 skip，避免 retry_scheduled 后被立即抢占。
    """

    item_list = [dict(row) for row in item_rows]
    current_item = _current_or_first_manifest_item(job_row=job_row, item_rows=item_list)
    recovery_input = build_batch_attachment_job_recovery_input(
        job_row,
        item_list,
        now=now,
    )
    recovery_outcome = recover_job(recovery_input, now=now)
    task_state = TaskState(str(job_row["task_state"]))

    if recovery_outcome.decision == "converge_succeeded":
        return BatchAttachmentRecoveryDecision(
            branch="finalize",
            recovery_input=recovery_input,
            recovery_outcome=recovery_outcome,
            current_item=current_item,
        )

    if recovery_outcome.decision in {"resume_running", "leave_as_is"}:
        return BatchAttachmentRecoveryDecision(
            branch="skip",
            recovery_input=recovery_input,
            recovery_outcome=recovery_outcome,
            current_item=current_item,
        )

    if current_item is None:
        return BatchAttachmentRecoveryDecision(
            branch="skip",
            recovery_input=recovery_input,
            recovery_outcome=recovery_outcome,
            current_item=None,
            reason="missing_manifest_item",
        )

    if task_state is TaskState.QUEUED and _has_future_lease(current_item, now=now):
        return BatchAttachmentRecoveryDecision(
            branch="skip",
            recovery_input=recovery_input,
            recovery_outcome=recovery_outcome,
            current_item=current_item,
            reason="retry_backoff_active",
        )

    if _retry_budget_exhausted(job_row=job_row, current_item=current_item):
        return BatchAttachmentRecoveryDecision(
            branch="fail",
            recovery_input=recovery_input,
            recovery_outcome=recovery_outcome,
            current_item=current_item,
            reason="lease_expired_retry_exhausted",
        )

    return BatchAttachmentRecoveryDecision(
        branch="claim",
        recovery_input=recovery_input,
        recovery_outcome=recovery_outcome,
        current_item=current_item,
    )


def _has_persisted_batch_result(
    *,
    job_row: RowMapping | Mapping[str, Any],
    item_rows: Sequence[Mapping[str, Any]],
) -> bool:
    if str(job_row.get("job_type")) != BATCH_ATTACHMENT_JOB_TYPE:
        return False
    if str(job_row.get("business_ref_type")) != BATCH_ATTACHMENT_BUSINESS_REF_TYPE:
        return False
    if not item_rows:
        return False

    projected_statuses = [
        _project_manifest_item_status(job_row=job_row, item_row=item_row)
        for item_row in item_rows
    ]
    if any(status == "processing" for status in projected_statuses):
        return False
    if all(status == "failed" for status in projected_statuses):
        return False
    return any(status in {"confirmed", "requires_user_action"} for status in projected_statuses)


def _project_manifest_item_status(
    *,
    job_row: RowMapping | Mapping[str, Any],
    item_row: Mapping[str, Any],
) -> _ProjectedBatchItemStatus:
    if str(item_row.get("job_id")) != str(job_row["id"]):
        return "processing"
    if int(item_row.get("job_version", 0)) != int(job_row["job_version"]):
        return "processing"

    source_file_id = _manifest_source_file_id(item_row)
    if source_file_id is None:
        return "processing"

    item_state = TaskState(str(item_row.get("task_state", "pending")))
    if item_state in {TaskState.PENDING, TaskState.QUEUED, TaskState.RUNNING}:
        # 中文说明：重试现场可能残留上一轮 `last_error`。只要 manifest item
        # 仍处于非终态，就不能把残留错误当成已落盘业务结果，否则会把
        # “一条成功 + 一条仍在 running” 错收敛成 partial success。
        return "processing"
    manifest_error = _manifest_error_payload(item_row)
    if manifest_error is not None:
        return "failed"
    if item_state in {TaskState.FAILED, TaskState.CANCELLED, TaskState.EXPIRED}:
        return "failed"

    snapshot = load_ocr_job_snapshot(
        company_id=str(job_row["company_id"]),
        source_file_id=source_file_id,
    )
    if snapshot is None:
        return "processing"

    task_state = snapshot.task_state
    verification_status = snapshot.verification_status
    if verification_status is VerificationStatus.FAIL:
        return "failed"
    if task_state is TaskState.REQUIRES_USER_ACTION:
        return "requires_user_action"
    if (
        task_state is TaskState.SUCCEEDED
        and verification_status is VerificationStatus.WARN
    ):
        return "requires_user_action"
    if task_state is TaskState.SUCCEEDED:
        return "confirmed"
    if task_state in {TaskState.FAILED, TaskState.CANCELLED, TaskState.EXPIRED}:
        return "failed"
    return "processing"


def _manifest_error_payload(item_row: Mapping[str, Any]) -> Mapping[str, Any] | None:
    last_error = item_row.get("last_error")
    if not isinstance(last_error, str) or last_error == "":
        if TaskState(str(item_row.get("task_state", "pending"))) is TaskState.FAILED:
            return {"failure_reason": "manifest item is failed"}
        return None
    try:
        payload = json.loads(last_error)
    except json.JSONDecodeError:
        return {"failure_reason": last_error}
    if not isinstance(payload, Mapping):
        return {"failure_reason": last_error}
    if payload.get("error_code") is not None or payload.get("failure_reason") is not None:
        return payload
    return None


def _current_or_first_manifest_item(
    *,
    job_row: RowMapping | Mapping[str, Any],
    item_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    current_id = job_row.get("current_job_item_id")
    if current_id is not None:
        for item_row in item_rows:
            if str(item_row.get("id")) == str(current_id):
                return dict(item_row)
    return dict(item_rows[0]) if item_rows else None


def _blocked_item_is_current(
    *,
    job_row: RowMapping | Mapping[str, Any],
    current_item: Mapping[str, Any] | None,
) -> bool:
    if current_item is None or job_row.get("current_job_item_id") is None:
        return False
    return (
        str(job_row["current_job_item_id"]) == str(current_item.get("id"))
        and int(current_item.get("job_version", 0)) == int(job_row["job_version"])
    )


def _retry_budget_exhausted(
    *,
    job_row: RowMapping | Mapping[str, Any],
    current_item: Mapping[str, Any],
) -> bool:
    if not bool(job_row.get("retryable", True)):
        return True
    if int(job_row.get("attempt_count", 0)) >= int(job_row.get("max_attempts", 3)):
        return True
    return int(current_item.get("attempt_count", 0)) >= int(
        current_item.get("max_attempts", 3)
    )


def _has_future_lease(item_row: Mapping[str, Any], *, now: datetime) -> bool:
    lease_expires_at = _item_datetime(item_row, "lease_expires_at")
    return lease_expires_at is not None and lease_expires_at > now


def _recovery_lease_expires_at(
    *,
    job_row: RowMapping | Mapping[str, Any],
    current_item: Mapping[str, Any] | None,
    now: datetime,
) -> datetime | None:
    parsed = _item_datetime(current_item, "lease_expires_at")
    if parsed is not None:
        return parsed
    if current_item is None:
        return None

    # 中文说明：批量 API 的 snapshot sync 会把 parent/manifest 标成 running，
    # 但不会写实际 worker lease_owner / lease_expires_at。这个状态不是活跃租约，
    # 必须通过 unified recovery 归入可重新 claim 的过期分支；否则首次 worker
    # pickup 会被误判为 `resume_running` 并永久跳过。
    if (
        TaskState(str(job_row.get("task_state"))) is TaskState.RUNNING
        and TaskState(str(current_item.get("task_state", "pending"))) is TaskState.RUNNING
    ):
        return now
    return None


def _manifest_source_file_id(item_row: Mapping[str, Any]) -> str | None:
    raw_value = item_row.get("resume_target") or item_row.get("item_key")
    if raw_value is None:
        return None
    source_file_id = str(raw_value)
    return source_file_id if source_file_id != "" else None


def _item_datetime(item_row: Mapping[str, Any] | None, key: str) -> datetime | None:
    if item_row is None or item_row.get(key) is None:
        return None
    value = item_row[key]
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
