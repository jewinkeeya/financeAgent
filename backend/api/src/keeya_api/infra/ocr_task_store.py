from __future__ import annotations

from keeya_api.infra.ocr_task.employee_actions import resolve_employee_team_action

# 本 facade 是 OCR 任务 store 的唯一兼容入口。外部调用方继续从
# `keeya_api.infra.ocr_task_store` 导入公开 API；实际实现下沉到 `ocr_task.*`，
# 以避免大文件继续承载任务提交、运行、人工动作、恢复和摘要全部职责。
from keeya_api.infra.ocr_task.models import (
    OCR_JOB_TYPE,
    CancelledConfirmFieldsActionError,
    CancelledRequiredActionError,
    ConfirmFieldsActionConflictError,
    ConfirmFieldsActionNotFoundError,
    ConfirmFieldsResolution,
    ExpiredConfirmFieldsActionError,
    ExpiredRequiredActionError,
    OcrChecksumDuplicateConflictError,
    OcrJobRecord,
    OcrProcessingDecision,
    OcrTaskNotFoundError,
    OcrTaskStoreError,
    OcrTaskSummary,
    PendingConfirmFieldsAction,
    PendingRequiredAction,
    RequiredActionConflictError,
    RequiredActionGuardResult,
    RequiredActionNotFoundError,
    SourceFileNotFoundError,
    StaleConfirmFieldsActionError,
    StaleRequiredActionError,
)
from keeya_api.infra.ocr_task.processing import apply_processing_decision, mark_job_failed
from keeya_api.infra.ocr_task.required_actions import (
    get_pending_confirm_fields_action,
    get_pending_required_action,
    guard_confirm_fields_action,
    guard_mark_invalid_action,
    guard_required_action,
    resolve_confirm_fields,
    resolve_mark_invalid,
)
from keeya_api.infra.ocr_task.runtime import (
    get_next_queued_job,
    mark_job_running,
    request_job_cancel,
)
from keeya_api.infra.ocr_task.submission import create_ocr_submission
from keeya_api.infra.ocr_task.summary import get_ocr_task_summary

__all__ = [
    "OCR_JOB_TYPE",
    "OcrTaskStoreError",
    "SourceFileNotFoundError",
    "OcrChecksumDuplicateConflictError",
    "RequiredActionNotFoundError",
    "ExpiredRequiredActionError",
    "StaleRequiredActionError",
    "CancelledRequiredActionError",
    "ConfirmFieldsActionNotFoundError",
    "ExpiredConfirmFieldsActionError",
    "StaleConfirmFieldsActionError",
    "CancelledConfirmFieldsActionError",
    "OcrTaskNotFoundError",
    "RequiredActionConflictError",
    "ConfirmFieldsActionConflictError",
    "OcrJobRecord",
    "OcrProcessingDecision",
    "PendingConfirmFieldsAction",
    "PendingRequiredAction",
    "ConfirmFieldsResolution",
    "OcrTaskSummary",
    "RequiredActionGuardResult",
    "create_ocr_submission",
    "get_next_queued_job",
    "mark_job_running",
    "request_job_cancel",
    "apply_processing_decision",
    "mark_job_failed",
    "guard_confirm_fields_action",
    "guard_mark_invalid_action",
    "guard_required_action",
    "get_pending_confirm_fields_action",
    "get_pending_required_action",
    "resolve_confirm_fields",
    "resolve_mark_invalid",
    "resolve_employee_team_action",
    "get_ocr_task_summary",
]
