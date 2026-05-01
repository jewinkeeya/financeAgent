from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal, TypedDict
from uuid import uuid4

from sqlalchemy import bindparam, text

from keeya_api.application.batch_attachment import (
    BatchAttachmentApplicationError,
    BatchAttachmentConflictError,
    BatchAttachmentSummary,
    process_batch_attachments,
)
from keeya_api.infra.batch_attachment_store import (
    OCR_RESULT_FAILED_ERROR_CODE,
    BatchContextNotFoundError,
    get_batch_context,
    load_ocr_job_snapshot,
)
from keeya_api.infra.database import get_engine
from keeya_contracts.auth import AuthContext
from keeya_domain import AppRole, Channel, SourceChannel, TaskState, VerificationStatus
from keeya_skills.ingestion.batch_envelope import (
    aggregate_batch,
    ensure_all_failures_visible,
    ensure_failed_items_are_actionable,
    project_for_desktop,
    project_for_team_bot_compact,
)
from keeya_skills.ingestion.batch_summary_schema import (
    BATCH_SIZE_LIMIT,
    BatchItemFilter,
    BatchStatus,
    BatchSummary,
    FileResult,
    TeamBotCompactBatchView,
)

MAX_SOURCE_BATCH_ID_LENGTH = 64
MAX_SOURCE_FILE_ID_LENGTH = 64
_SOURCE_BATCH_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]+$")

BatchOcrItemStatus = Literal["processing", "confirmed", "requires_user_action", "failed"]
BatchOcrView = Literal["desktop_full"]


class BatchOcrApplicationError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        reason_code: str,
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.status_code = status_code


class BatchOcrNotFoundError(BatchOcrApplicationError):
    def __init__(self, source_batch_id: str) -> None:
        super().__init__(
            f"batch OCR context not found for source_batch_id={source_batch_id}",
            reason_code="BATCH_NOT_FOUND",
            status_code=404,
        )


class BatchOcrConflictError(BatchOcrApplicationError):
    def __init__(self, message: str, *, reason_code: str) -> None:
        super().__init__(message, reason_code=reason_code, status_code=409)


class BatchOcrItem(TypedDict):
    file_id: str
    job_id: str | None
    status: BatchOcrItemStatus
    next_action: str | None
    error_code: str | None
    failure_reason: str | None


class BatchOcrSummary(TypedDict):
    view: BatchOcrView
    batch_id: str
    source_batch_id: str
    batch_hash: str
    status: BatchStatus
    total_files: int
    auto_confirmed_count: int
    requires_user_action_count: int
    failed_count: int
    processing_count: int
    items: list[BatchOcrItem]


def submit_batch_ocr(
    *,
    file_ids: Sequence[str],
    source_batch_id: str | None,
    locale: str | None,
    auth_context: AuthContext,
) -> BatchOcrSummary:
    _assert_finance_desktop(auth_context, action="submit batch OCR")
    normalized_file_ids = _validate_file_ids(file_ids)
    resolved_batch_id = _normalize_or_generate_source_batch_id(source_batch_id)
    try:
        summary = process_batch_attachments(
            source_file_ids=normalized_file_ids,
            source_batch_id=resolved_batch_id,
            source_channel=SourceChannel.DESKTOP,
            actor_id=auth_context.actor_id,
            role=auth_context.role.value,
            channel=auth_context.channel,
            locale=locale,
            company_id=auth_context.company_id,
            auth_context=auth_context,
        )
    except BatchAttachmentConflictError as exc:
        raise BatchOcrConflictError(str(exc), reason_code=exc.reason_code) from exc
    except BatchAttachmentApplicationError as exc:
        raise BatchOcrApplicationError(
            str(exc),
            reason_code=exc.reason_code,
            status_code=_status_for_attachment_error(exc),
        ) from exc

    # POST 只委托既有 batch_attachment_process 创建 parent manifest
    # 和单文件 invoice_ocr job；这里仅把 job_ref 转成 /ocr/batch 的 job_id 投影。
    return _summary_from_batch_attachment(summary)


def get_batch_ocr(
    *,
    source_batch_id: str,
    item_status: BatchItemFilter | None,
    auth_context: AuthContext,
) -> BatchOcrSummary | TeamBotCompactBatchView:
    normalized_batch_id = _normalize_required_source_batch_id(source_batch_id)
    if _is_finance_desktop(auth_context):
        summary = _load_desktop_summary(
            company_id=auth_context.company_id,
            source_batch_id=normalized_batch_id,
        )
        return _filter_desktop_summary(summary, item_status=item_status)
    if _is_employee_team_bot(auth_context):
        full_summary = _load_desktop_summary(
            company_id=auth_context.company_id,
            source_batch_id=normalized_batch_id,
        )
        return _project_employee_team_bot_summary(full_summary, auth_context=auth_context)
    raise BatchOcrApplicationError(
        "batch OCR access is not allowed for this role or channel",
        reason_code="BATCH_FORBIDDEN",
        status_code=403,
    )


def _load_desktop_summary(*, company_id: str, source_batch_id: str) -> BatchOcrSummary:
    try:
        context = get_batch_context(company_id=company_id, source_batch_id=source_batch_id)
    except BatchContextNotFoundError as exc:
        raise BatchOcrNotFoundError(source_batch_id) from exc

    # GET 路径直接读取 manifest 和既有 OCR snapshot，不调用
    # process_batch_attachments；这样查询不会补创建 OCR job，也不会推进单文件状态。
    items = [
        _item_from_manifest_snapshot(
            company_id=company_id,
            source_file_id=manifest_item.source_file_id,
            manifest_error_code=manifest_item.error_code,
            manifest_failure_reason=manifest_item.failure_reason,
            manifest_next_action=manifest_item.next_action,
        )
        for manifest_item in context.items
    ]
    return _build_summary(
        batch_id=context.job_id,
        source_batch_id=source_batch_id,
        batch_hash=context.batch_hash,
        items=items,
    )


def _item_from_manifest_snapshot(
    *,
    company_id: str,
    source_file_id: str,
    manifest_error_code: str | None,
    manifest_failure_reason: str | None,
    manifest_next_action: str | None,
) -> BatchOcrItem:
    snapshot = load_ocr_job_snapshot(company_id=company_id, source_file_id=source_file_id)
    if snapshot is None:
        if manifest_error_code is not None:
            return {
                "file_id": source_file_id,
                "job_id": None,
                "status": "failed",
                "next_action": manifest_next_action or "upload_missing_file",
                "error_code": manifest_error_code,
                "failure_reason": manifest_failure_reason
                or "source file was not found or is not accessible",
            }
        return {
            "file_id": source_file_id,
            "job_id": None,
            "status": "processing",
            "next_action": None,
            "error_code": None,
            "failure_reason": None,
        }
    return _item_from_snapshot(
        source_file_id=source_file_id,
        job_id=snapshot.job_id,
        task_state=snapshot.task_state,
        verification_status=snapshot.verification_status,
        required_action_type=snapshot.required_action_type,
        error_code=snapshot.error_code,
    )


def _item_from_snapshot(
    *,
    source_file_id: str,
    job_id: str,
    task_state: TaskState,
    verification_status: VerificationStatus,
    required_action_type: str | None,
    error_code: str | None,
) -> BatchOcrItem:
    if task_state in {TaskState.PENDING, TaskState.QUEUED, TaskState.RUNNING}:
        return _processing_item(source_file_id=source_file_id, job_id=job_id)
    if verification_status is VerificationStatus.FAIL:
        return _failed_item(
            source_file_id=source_file_id,
            job_id=job_id,
            next_action=required_action_type or _failed_next_action(error_code),
            error_code=error_code or OCR_RESULT_FAILED_ERROR_CODE,
            failure_reason="OCR result failed verification",
        )
    if task_state is TaskState.REQUIRES_USER_ACTION:
        return _action_item(
            source_file_id=source_file_id,
            job_id=job_id,
            next_action=required_action_type,
        )
    if (
        task_state is TaskState.SUCCEEDED
        and verification_status is VerificationStatus.WARN
        and required_action_type is not None
    ):
        # 中文注释：WARN 只表示业务可信度仍需在界面可见，不等同于仍有待办动作。
        # finance 已确认后的 OCR job 会保持 succeeded/WARN 且清空 required_action_type；
        # 批量视图必须把这种状态当作已处理，避免重新暴露已消费的确认入口。
        return _action_item(
            source_file_id=source_file_id,
            job_id=job_id,
            next_action=required_action_type,
        )
    if task_state is TaskState.SUCCEEDED:
        return {
            "file_id": source_file_id,
            "job_id": job_id,
            "status": "confirmed",
            "next_action": None,
            "error_code": None,
            "failure_reason": None,
        }
    return _failed_item(
        source_file_id=source_file_id,
        job_id=job_id,
        next_action=_failed_next_action(error_code),
        error_code=error_code or OCR_RESULT_FAILED_ERROR_CODE,
        failure_reason="invoice OCR job did not complete successfully",
    )


def _processing_item(*, source_file_id: str, job_id: str | None) -> BatchOcrItem:
    return {
        "file_id": source_file_id,
        "job_id": job_id,
        "status": "processing",
        "next_action": None,
        "error_code": None,
        "failure_reason": None,
    }


def _action_item(
    *,
    source_file_id: str,
    job_id: str,
    next_action: str | None,
) -> BatchOcrItem:
    return {
        "file_id": source_file_id,
        "job_id": job_id,
        "status": "requires_user_action",
        "next_action": next_action or "confirm_fields",
        "error_code": None,
        "failure_reason": None,
    }


def _failed_item(
    *,
    source_file_id: str,
    job_id: str | None,
    next_action: str,
    error_code: str,
    failure_reason: str,
) -> BatchOcrItem:
    return {
        "file_id": source_file_id,
        "job_id": job_id,
        "status": "failed",
        "next_action": next_action,
        "error_code": error_code,
        "failure_reason": failure_reason,
    }


def _build_summary(
    *,
    batch_id: str,
    source_batch_id: str,
    batch_hash: str,
    items: Sequence[BatchOcrItem],
) -> BatchOcrSummary:
    processing_count = sum(1 for item in items if item["status"] == "processing")
    if processing_count:
        return {
            "view": "desktop_full",
            "batch_id": batch_id,
            "source_batch_id": source_batch_id,
            "batch_hash": batch_hash,
            "status": "processing",
            "total_files": len(items),
            "auto_confirmed_count": sum(1 for item in items if item["status"] == "confirmed"),
            "requires_user_action_count": sum(
                1 for item in items if item["status"] == "requires_user_action"
            ),
            "failed_count": sum(1 for item in items if item["status"] == "failed"),
            "processing_count": processing_count,
            "items": list(items),
        }

    terminal_summary = aggregate_batch(
        source_batch_id,
        [_file_result_from_item(item) for item in items],
    )
    if isinstance(terminal_summary, str):
        raise BatchOcrApplicationError(
            "batch size exceeds the supported limit",
            reason_code=terminal_summary,
            status_code=400,
        )
    ensure_all_failures_visible(terminal_summary)
    ensure_failed_items_are_actionable(terminal_summary)
    return _merge_terminal_summary(
        terminal_summary,
        items,
        batch_id=batch_id,
        batch_hash=batch_hash,
    )


def _summary_from_batch_attachment(summary: BatchAttachmentSummary) -> BatchOcrSummary:
    return {
        "view": "desktop_full",
        "batch_id": summary["batch_id"],
        "source_batch_id": summary["source_batch_id"],
        "batch_hash": summary["batch_hash"],
        "status": summary["status"],
        "total_files": summary["total_files"],
        "auto_confirmed_count": summary["auto_confirmed_count"],
        "requires_user_action_count": summary["requires_user_action_count"],
        "failed_count": summary["failed_count"],
        "processing_count": summary["processing_count"],
        "items": [
            {
                "file_id": item["file_id"],
                "job_id": _job_id_from_ref(item["job_ref"]),
                "status": item["status"],
                "next_action": item["next_action"],
                "error_code": item["error_code"],
                "failure_reason": item["failure_reason"],
            }
            for item in summary["items"]
        ],
    }


def _merge_terminal_summary(
    summary: BatchSummary,
    items: Sequence[BatchOcrItem],
    *,
    batch_id: str,
    batch_hash: str,
) -> BatchOcrSummary:
    item_by_file_id = {item["file_id"]: item for item in items}
    return {
        "view": "desktop_full",
        "batch_id": batch_id,
        "source_batch_id": summary["source_batch_id"],
        "batch_hash": batch_hash,
        "status": "completed",
        "total_files": summary["total_files"],
        "auto_confirmed_count": summary["auto_confirmed_count"],
        "requires_user_action_count": summary["requires_user_action_count"],
        "failed_count": summary["failed_count"],
        "processing_count": 0,
        "items": [item_by_file_id[item["file_id"]] for item in summary["items"]],
    }


def _filter_desktop_summary(
    summary: BatchOcrSummary,
    *,
    item_status: BatchItemFilter | None,
) -> BatchOcrSummary:
    if item_status is None:
        return summary
    summary_for_filter = _batch_summary_from_ocr_summary(summary)
    filtered = project_for_desktop(summary_for_filter, item_status=item_status)
    visible_file_ids = {item["file_id"] for item in filtered["items"]}
    return {
        **summary,
        "items": [item for item in summary["items"] if item["file_id"] in visible_file_ids],
    }


def _project_employee_team_bot_summary(
    summary: BatchOcrSummary,
    *,
    auth_context: AuthContext,
) -> TeamBotCompactBatchView:
    personal_file_ids = _load_personal_source_file_ids(
        company_id=auth_context.company_id,
        source_file_ids=[item["file_id"] for item in summary["items"]],
        actor_ids={auth_context.actor_id, auth_context.user_id or auth_context.actor_id},
    )
    return project_for_team_bot_compact(
        _batch_summary_from_ocr_summary(summary),
        personal_file_ids=personal_file_ids,
        job_id_by_file_id={item["file_id"]: item["job_id"] for item in summary["items"]},
    )


def _load_personal_source_file_ids(
    *,
    company_id: str,
    source_file_ids: Sequence[str],
    actor_ids: set[str],
) -> set[str]:
    if not source_file_ids:
        return set()
    engine = get_engine()
    with engine.begin() as connection:
        # 这里保持只读 source_files ownership 查询，但刻意不导入
        # migrations.schema，避免不同 mypy 调用形态把 migration module 识别为未类型化依赖。
        rows = connection.execute(
            text(
                "select id from source_files "
                "where company_id = :company_id "
                "and id in :source_file_ids "
                "and uploader_id in :actor_ids"
            ).bindparams(
                bindparam("source_file_ids", expanding=True),
                bindparam("actor_ids", expanding=True),
            ),
            {
                "company_id": company_id,
                "source_file_ids": list(source_file_ids),
                "actor_ids": list(actor_ids),
            },
        ).all()
    return {str(row[0]) for row in rows}


def _batch_summary_from_ocr_summary(summary: BatchOcrSummary) -> BatchSummary:
    return {
        "status": summary["status"],
        "source_batch_id": summary["source_batch_id"],
        "total_files": summary["total_files"],
        "auto_confirmed_count": summary["auto_confirmed_count"],
        "requires_user_action_count": summary["requires_user_action_count"],
        "failed_count": summary["failed_count"],
        "items": [_file_result_from_item(item) for item in summary["items"]],
    }


def _file_result_from_item(item: BatchOcrItem) -> FileResult:
    return {
        "file_id": item["file_id"],
        "status": item["status"],
        "next_action": item["next_action"],
        "error_code": item["error_code"],
    }


def _validate_file_ids(file_ids: Sequence[str]) -> tuple[str, ...]:
    normalized_ids = tuple(file_id.strip() for file_id in file_ids)
    if not normalized_ids:
        raise BatchOcrApplicationError(
            "batch OCR request must contain at least one file_id",
            reason_code="EMPTY_BATCH",
            status_code=400,
        )
    if len(normalized_ids) > BATCH_SIZE_LIMIT:
        raise BatchOcrApplicationError(
            "batch size exceeds the supported limit",
            reason_code="BATCH_SIZE_EXCEEDED",
            status_code=400,
        )
    if len(set(normalized_ids)) != len(normalized_ids):
        raise BatchOcrApplicationError(
            "batch OCR file_ids must be unique",
            reason_code="DUPLICATE_FILE_ID",
            status_code=400,
        )
    if any(not file_id for file_id in normalized_ids):
        raise BatchOcrApplicationError(
            "file_id cannot be empty",
            reason_code="INVALID_FILE_ID",
            status_code=400,
        )
    if any(len(file_id) > MAX_SOURCE_FILE_ID_LENGTH for file_id in normalized_ids):
        raise BatchOcrApplicationError(
            "file_id exceeds maximum length",
            reason_code="INVALID_FILE_ID",
            status_code=400,
        )
    return normalized_ids


def _normalize_or_generate_source_batch_id(source_batch_id: str | None) -> str:
    if source_batch_id is None:
        return f"batch_ocr_{uuid4()}"
    return _normalize_required_source_batch_id(source_batch_id)


def _normalize_required_source_batch_id(source_batch_id: str) -> str:
    normalized_batch_id = source_batch_id.strip()
    if not normalized_batch_id:
        raise BatchOcrApplicationError(
            "source_batch_id is required",
            reason_code="BATCH_ID_REQUIRED",
            status_code=400,
        )
    if len(normalized_batch_id) > MAX_SOURCE_BATCH_ID_LENGTH:
        raise BatchOcrApplicationError(
            "source_batch_id exceeds maximum length",
            reason_code="BATCH_ID_INVALID",
            status_code=400,
        )
    if _SOURCE_BATCH_ID_PATTERN.fullmatch(normalized_batch_id) is None:
        raise BatchOcrApplicationError(
            "source_batch_id contains unsupported characters",
            reason_code="BATCH_ID_INVALID",
            status_code=400,
        )
    return normalized_batch_id


def _assert_finance_desktop(auth_context: AuthContext, *, action: str) -> None:
    if not _is_finance_desktop(auth_context):
        raise BatchOcrApplicationError(
            f"{action} requires finance desktop context",
            reason_code="BATCH_FORBIDDEN",
            status_code=403,
        )


def _is_finance_desktop(auth_context: AuthContext) -> bool:
    return auth_context.role is AppRole.FINANCE and auth_context.channel is Channel.DESKTOP


def _is_employee_team_bot(auth_context: AuthContext) -> bool:
    # AI 编辑注释：department_head 在批量附件/OCR 的“本人提交报销”入口上
    # 与 employee 共用同一 Teams 轻量能力边界；审批职责仍由独立节点控制。
    return (
        auth_context.role in {AppRole.EMPLOYEE, AppRole.DEPARTMENT_HEAD}
        and auth_context.channel is Channel.TEAM_BOT
    )


def _job_id_from_ref(job_ref: str) -> str | None:
    if job_ref.startswith("invoice_ocr:"):
        return job_ref.split(":", 1)[1]
    return None


def _failed_next_action(error_code: str | None) -> str:
    if error_code in {"LEASE_EXPIRED", "TIMEOUT", "USER_ACTION_DEADLINE_EXCEEDED"}:
        return "retry_batch"
    return "contact_support"


def _status_for_attachment_error(exc: BatchAttachmentApplicationError) -> int:
    if exc.reason_code in {
        "BATCH_SIZE_EXCEEDED",
        "EMPTY_BATCH",
        "DUPLICATE_SOURCE_FILE_ID",
        "INVALID_SOURCE_FILE_ID",
        "BATCH_ID_REQUIRED",
        "BATCH_ID_INVALID",
    }:
        return 400
    return exc.status_code
