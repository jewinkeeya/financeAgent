from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, TypedDict

from keeya_api.application.ocr import submit_invoice_ocr
from keeya_api.infra.batch_attachment_store import (
    OCR_RESULT_FAILED_ERROR_CODE,
    OCR_SUBMISSION_REJECTED_ERROR_CODE,
    SOURCE_FILE_NOT_FOUND_ERROR_CODE,
    BatchContextNotFoundError,
    BatchManifestConflictError,
    OcrJobSnapshot,
    get_batch_context,
    get_or_create_batch_context,
    load_ocr_job_snapshot,
    source_file_exists_for_company,
    sync_batch_context_state,
)
from keeya_api.infra.ocr_task_store import SourceFileNotFoundError
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import OcrParseInvoiceRequestContract
from keeya_domain import AppRole, Channel, SourceChannel, TaskState, VerificationStatus
from keeya_skills.ingestion.batch_envelope import aggregate_batch
from keeya_skills.ingestion.batch_summary_schema import (
    BATCH_SIZE_LIMIT,
    BatchSummary,
    FileResult,
)

BATCH_ATTACHMENT_JOB_TYPE = "batch_attachment_process"
MAX_SOURCE_BATCH_ID_LENGTH = 64
MAX_SOURCE_FILE_ID_LENGTH = 64

BatchAttachmentItemStatus = Literal["processing", "confirmed", "requires_user_action", "failed"]
BatchAttachmentStatus = Literal["processing", "completed"]


class BatchAttachmentApplicationError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        reason_code: str,
        status_code: int = 422,
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.status_code = status_code


class BatchAttachmentValidationError(BatchAttachmentApplicationError):
    pass


class BatchAttachmentNotFoundError(BatchAttachmentApplicationError):
    def __init__(self, message: str, *, reason_code: str) -> None:
        super().__init__(message, reason_code=reason_code, status_code=404)


class BatchAttachmentConflictError(BatchAttachmentApplicationError):
    def __init__(self, message: str, *, reason_code: str) -> None:
        super().__init__(message, reason_code=reason_code, status_code=409)


class BatchAttachmentItem(TypedDict):
    file_id: str
    status: BatchAttachmentItemStatus
    job_ref: str
    next_action: str | None
    error_code: str | None
    failure_reason: str | None


class BatchAttachmentSummary(TypedDict):
    batch_id: str
    source_batch_id: str
    batch_hash: str
    status: BatchAttachmentStatus
    total_files: int
    auto_confirmed_count: int
    requires_user_action_count: int
    failed_count: int
    processing_count: int
    items: list[BatchAttachmentItem]


def process_batch_attachments(
    *,
    source_file_ids: Sequence[str],
    source_batch_id: str | None,
    source_channel: SourceChannel,
    actor_id: str,
    role: str,
    channel: Channel,
    locale: str | None,
    company_id: str,
    auth_context: AuthContext,
) -> BatchAttachmentSummary:
    _validate_batch_runtime_context(
        source_channel=source_channel,
        role=role,
        channel=channel,
        company_id=company_id,
        auth_context=auth_context,
    )
    normalized_batch_id = _normalize_source_batch_id(source_batch_id)
    normalized_file_ids = _validate_source_file_ids(source_file_ids)
    try:
        context = get_or_create_batch_context(
            company_id=company_id,
            source_batch_id=normalized_batch_id,
            source_file_ids=normalized_file_ids,
            source_channel=source_channel,
            initiator_id=actor_id,
        )
    except BatchManifestConflictError as exc:
        raise BatchAttachmentConflictError(str(exc), reason_code=exc.reason_code) from exc

    # 批量 POST 只能受理单文件 invoice_ocr job，不能直接触碰 invoices 或
    # OCR worker runtime。重试时 create_ocr_submission 的 dedupe 会复用既有 OCR job，
    # batch 层只负责 manifest 和可见快照。
    items: list[BatchAttachmentItem] = []
    for manifest_item in context.items:
        if manifest_item.error_code is not None:
            items.append(
                _project_file_from_existing_state(
                    company_id=company_id,
                    source_file_id=manifest_item.source_file_id,
                    manifest_item_id=manifest_item.id,
                    manifest_error_code=manifest_item.error_code,
                    manifest_failure_reason=manifest_item.failure_reason,
                    manifest_next_action=manifest_item.next_action,
                )
            )
            continue
        items.append(
            _submit_or_project_file(
                company_id=company_id,
                source_file_id=manifest_item.source_file_id,
                manifest_item_id=manifest_item.id,
                source_channel=source_channel,
                actor_id=actor_id,
                role=role,
                channel=channel,
                locale=locale,
                auth_context=auth_context,
            )
        )
    return _build_batch_summary(
        company_id=company_id,
        batch_id=context.job_id,
        source_batch_id=context.source_batch_id,
        batch_hash=context.batch_hash,
        items=items,
    )


def get_batch_attachment_summary(
    *,
    source_batch_id: str,
    auth_context: AuthContext,
) -> BatchAttachmentSummary:
    _validate_batch_runtime_context(
        source_channel=SourceChannel.DESKTOP,
        role=auth_context.role.value,
        channel=auth_context.channel,
        company_id=auth_context.company_id,
        auth_context=auth_context,
    )
    try:
        context = get_batch_context(
            company_id=auth_context.company_id,
            source_batch_id=source_batch_id,
        )
    except BatchContextNotFoundError as exc:
        raise BatchAttachmentNotFoundError(str(exc), reason_code=exc.reason_code) from exc

    # GET 是只读快照查询。它只读取 parent manifest 和现有 invoice_ocr summary，
    # 不补创建 OCR job，避免“查看批次”产生新的正式处理副作用。
    items = [
        _project_file_from_existing_state(
            company_id=auth_context.company_id,
            source_file_id=manifest_item.source_file_id,
            manifest_item_id=manifest_item.id,
            manifest_error_code=manifest_item.error_code,
            manifest_failure_reason=manifest_item.failure_reason,
            manifest_next_action=manifest_item.next_action,
        )
        for manifest_item in context.items
    ]
    return _build_batch_summary(
        company_id=auth_context.company_id,
        batch_id=context.job_id,
        source_batch_id=context.source_batch_id,
        batch_hash=context.batch_hash,
        items=items,
    )


def _submit_or_project_file(
    *,
    company_id: str,
    source_file_id: str,
    manifest_item_id: str,
    source_channel: SourceChannel,
    actor_id: str,
    role: str,
    channel: Channel,
    locale: str | None,
    auth_context: AuthContext,
) -> BatchAttachmentItem:
    if not source_file_exists_for_company(company_id=company_id, source_file_id=source_file_id):
        return _manifest_failure_item(
            source_file_id=source_file_id,
            manifest_item_id=manifest_item_id,
            error_code=SOURCE_FILE_NOT_FOUND_ERROR_CODE,
            failure_reason="source file was not found or is not accessible",
            next_action="upload_missing_file",
        )

    try:
        submit_invoice_ocr(
            OcrParseInvoiceRequestContract(
                source_file_id=source_file_id,
                source_channel=source_channel,
                actor_id=actor_id,
                role=role,
                channel=channel,
                locale=locale,
                company_id=company_id,
            ),
            auth_context=auth_context,
        )
    except SourceFileNotFoundError:
        return _manifest_failure_item(
            source_file_id=source_file_id,
            manifest_item_id=manifest_item_id,
            error_code=SOURCE_FILE_NOT_FOUND_ERROR_CODE,
            failure_reason="source file was not found or is not accessible",
            next_action="upload_missing_file",
        )
    except Exception as exc:  # noqa: BLE001 - 单文件失败必须被隔离到 item 级别。
        return _manifest_failure_item(
            source_file_id=source_file_id,
            manifest_item_id=manifest_item_id,
            error_code=OCR_SUBMISSION_REJECTED_ERROR_CODE,
            failure_reason=str(exc) or "invoice OCR submission was rejected",
            next_action="retry_batch",
        )

    snapshot = load_ocr_job_snapshot(company_id=company_id, source_file_id=source_file_id)
    if snapshot is None:
        return _manifest_failure_item(
            source_file_id=source_file_id,
            manifest_item_id=manifest_item_id,
            error_code=OCR_SUBMISSION_REJECTED_ERROR_CODE,
            failure_reason="invoice OCR submission was not materialized",
            next_action="retry_batch",
        )
    return _project_snapshot(snapshot)


def _project_file_from_existing_state(
    *,
    company_id: str,
    source_file_id: str,
    manifest_item_id: str,
    manifest_error_code: str | None,
    manifest_failure_reason: str | None,
    manifest_next_action: str | None,
) -> BatchAttachmentItem:
    snapshot = load_ocr_job_snapshot(company_id=company_id, source_file_id=source_file_id)
    if snapshot is not None:
        return _project_snapshot(snapshot)
    if manifest_error_code is not None:
        return _manifest_failure_item(
            source_file_id=source_file_id,
            manifest_item_id=manifest_item_id,
            error_code=manifest_error_code,
            failure_reason=manifest_failure_reason
            or "source file was not found or is not accessible",
            next_action=manifest_next_action or "upload_missing_file",
        )
    return {
        "file_id": source_file_id,
        "status": "processing",
        "job_ref": f"batch_manifest_item:{manifest_item_id}",
        "next_action": None,
        "error_code": None,
        "failure_reason": None,
    }


def _build_batch_summary(
    *,
    company_id: str,
    batch_id: str,
    source_batch_id: str,
    batch_hash: str,
    items: Sequence[BatchAttachmentItem],
) -> BatchAttachmentSummary:
    processing_count = sum(1 for item in items if item["status"] == "processing")
    if processing_count:
        # 有 processing item 时，批次还只是 API 快照，不能调用 aggregate_batch；
        # 终态 helper 只在所有 invoice_ocr 文件完成或失败后才允许生成 completed summary。
        summary: BatchAttachmentSummary = {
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
    else:
        terminal_results: list[FileResult] = [
            {
                "file_id": item["file_id"],
                "status": item["status"],
                "next_action": item["next_action"],
                "error_code": item["error_code"],
            }
            for item in items
        ]
        terminal_summary = aggregate_batch(source_batch_id, terminal_results)
        if isinstance(terminal_summary, str):
            raise BatchAttachmentValidationError(
                "batch size exceeds the supported limit",
                reason_code=terminal_summary,
            )
        summary = _merge_terminal_summary(
            terminal_summary,
            items,
            batch_id=batch_id,
            batch_hash=batch_hash,
        )

    sync_batch_context_state(
        company_id=company_id,
        source_batch_id=source_batch_id,
        items=summary["items"],
    )
    return summary


def _merge_terminal_summary(
    summary: BatchSummary,
    items: Sequence[BatchAttachmentItem],
    *,
    batch_id: str,
    batch_hash: str,
) -> BatchAttachmentSummary:
    item_by_file_id = {item["file_id"]: item for item in items}
    return {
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


def _project_snapshot(snapshot: OcrJobSnapshot) -> BatchAttachmentItem:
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
        and snapshot.required_action_type is not None
    ):
        # 中文注释：批量 POST 也会复用已有单文件 OCR snapshot；如果该 snapshot
        # 已经通过 finance 确认，状态会是 succeeded/WARN 但不再携带 required action。
        # 这种情况要投影为 confirmed，否则新建批次会错误展示已消费的确认动作。
        return {
            "file_id": snapshot.source_file_id,
            "status": "requires_user_action",
            "job_ref": f"invoice_ocr:{snapshot.job_id}",
            "next_action": snapshot.required_action_type,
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


def _manifest_failure_item(
    *,
    source_file_id: str,
    manifest_item_id: str,
    error_code: str,
    failure_reason: str,
    next_action: str,
) -> BatchAttachmentItem:
    return {
        "file_id": source_file_id,
        "status": "failed",
        "job_ref": f"batch_manifest_item:{manifest_item_id}",
        "next_action": next_action,
        "error_code": error_code,
        "failure_reason": failure_reason,
    }


def _failed_next_action(snapshot: OcrJobSnapshot) -> str:
    if snapshot.required_action_type is not None:
        return snapshot.required_action_type
    if snapshot.error_code in {"LEASE_EXPIRED", "TIMEOUT", "USER_ACTION_DEADLINE_EXCEEDED"}:
        return "retry_batch"
    return "contact_support"


def _validate_batch_runtime_context(
    *,
    source_channel: SourceChannel,
    role: str,
    channel: Channel,
    company_id: str,
    auth_context: AuthContext,
) -> None:
    if company_id != auth_context.company_id:
        raise BatchAttachmentValidationError(
            "request company_id does not match auth context",
            reason_code="BATCH_COMPANY_MISMATCH",
        )
    if role != auth_context.role.value:
        raise BatchAttachmentValidationError(
            "request role does not match auth context",
            reason_code="BATCH_ROLE_MISMATCH",
        )
    if channel is not auth_context.channel:
        raise BatchAttachmentValidationError(
            "request channel does not match auth context",
            reason_code="BATCH_CHANNEL_MISMATCH",
        )
    if source_channel is not SourceChannel.DESKTOP:
        raise BatchAttachmentValidationError(
            "batch attachment process currently only supports desktop source channel",
            reason_code="SOURCE_CHANNEL_INVALID",
        )
    if auth_context.role is not AppRole.FINANCE:
        raise BatchAttachmentValidationError(
            "batch attachment process requires finance role",
            reason_code="BATCH_FORBIDDEN",
            status_code=403,
        )
    if auth_context.channel is not Channel.DESKTOP or channel is not Channel.DESKTOP:
        raise BatchAttachmentValidationError(
            "batch attachment process requires desktop channel",
            reason_code="BATCH_FORBIDDEN",
            status_code=403,
        )


def _validate_source_file_ids(source_file_ids: Sequence[str]) -> tuple[str, ...]:
    normalized_ids = tuple(source_file_id.strip() for source_file_id in source_file_ids)
    if not normalized_ids:
        raise BatchAttachmentValidationError(
            "batch must contain at least one source file",
            reason_code="EMPTY_BATCH",
        )
    if len(normalized_ids) > BATCH_SIZE_LIMIT:
        raise BatchAttachmentValidationError(
            "batch size exceeds the supported limit",
            reason_code="BATCH_SIZE_EXCEEDED",
        )
    if len(set(normalized_ids)) != len(normalized_ids):
        raise BatchAttachmentValidationError(
            "batch source_file_ids must be unique",
            reason_code="DUPLICATE_SOURCE_FILE_ID",
        )
    if any(not source_file_id for source_file_id in normalized_ids):
        raise BatchAttachmentValidationError(
            "source_file_id cannot be empty",
            reason_code="INVALID_SOURCE_FILE_ID",
        )
    if any(len(source_file_id) > MAX_SOURCE_FILE_ID_LENGTH for source_file_id in normalized_ids):
        raise BatchAttachmentValidationError(
            "source_file_id exceeds maximum length",
            reason_code="INVALID_SOURCE_FILE_ID",
        )
    return normalized_ids


def _normalize_source_batch_id(source_batch_id: str | None) -> str:
    if source_batch_id is None:
        raise BatchAttachmentValidationError(
            "source_batch_id is required",
            reason_code="BATCH_ID_REQUIRED",
        )
    normalized_batch_id = source_batch_id.strip()
    if not normalized_batch_id:
        raise BatchAttachmentValidationError(
            "source_batch_id is required",
            reason_code="BATCH_ID_REQUIRED",
        )
    if len(normalized_batch_id) > MAX_SOURCE_BATCH_ID_LENGTH:
        raise BatchAttachmentValidationError(
            "source_batch_id exceeds maximum length",
            reason_code="BATCH_ID_INVALID",
        )
    return normalized_batch_id
