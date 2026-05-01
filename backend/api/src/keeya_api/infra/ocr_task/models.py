from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from keeya_domain import (
    RequestSource,
    RequiredActionType,
    SourceChannel,
    TaskState,
    VerificationStatus,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。


OCR_JOB_TYPE = "invoice_ocr"
OCR_BUSINESS_REF_TYPE = "source_file"
OCR_CHECKER_NAME = "invoice_parse_checker"
OCR_CHECKER_RULE_VERSION = "invoice_parse_checker_v1"
OCR_JOB_ITEM_KEYS: tuple[str, ...] = (
    "prepare_input",
    "parse_document",
    "run_checker",
    "persist_result",
    "publish_notification",
)
ACTION_DEADLINE_HOURS = 24
OCR_LEASE_TTL_SECONDS = 45
EXPIRED_REASON_USER_ACTION_DEADLINE_EXCEEDED = "user_action_deadline_exceeded"
EXPIRED_REASON_SUPERSEDED_BY_NEWER_VERSION = "superseded_by_newer_version"
TIMEOUT_REASON_LEASE_EXPIRED = "lease_expired"
EMPLOYEE_RESOLUTION_AUDIT_ACTION = "ocr.employee_action_resolved"
EMPLOYEE_RESOLUTION_SCHEMA = "ocr_employee_resolution_v1"
_TERMINAL_TASK_STATES = {
    TaskState.SUCCEEDED,
    TaskState.FAILED,
    TaskState.CANCELLED,
    TaskState.EXPIRED,
}

_REQUEST_SOURCE_BY_SOURCE_CHANNEL = {
    SourceChannel.DESKTOP: RequestSource.PAGE_ACTION,
    SourceChannel.TEAM_BOT: RequestSource.BOT_CARD,
    SourceChannel.SHARE: RequestSource.WEBHOOK,
    SourceChannel.SYSTEM: RequestSource.SCHEDULER,
}


class OcrTaskStoreError(RuntimeError):
    pass


class SourceFileNotFoundError(OcrTaskStoreError):
    pass


class OcrChecksumDuplicateConflictError(OcrTaskStoreError):
    reason_code = "ocr_checksum_duplicate_conflict"


class RequiredActionNotFoundError(OcrTaskStoreError):
    pass


class ExpiredRequiredActionError(RequiredActionNotFoundError):
    pass


class StaleRequiredActionError(RequiredActionNotFoundError):
    pass


class CancelledRequiredActionError(RequiredActionNotFoundError):
    pass


class ConfirmFieldsActionNotFoundError(RequiredActionNotFoundError):
    pass


class ExpiredConfirmFieldsActionError(
    ExpiredRequiredActionError,
    ConfirmFieldsActionNotFoundError,
):
    pass


class StaleConfirmFieldsActionError(
    StaleRequiredActionError,
    ConfirmFieldsActionNotFoundError,
):
    pass


class CancelledConfirmFieldsActionError(
    CancelledRequiredActionError,
    ConfirmFieldsActionNotFoundError,
):
    pass


class OcrTaskNotFoundError(OcrTaskStoreError):
    pass


class RequiredActionConflictError(OcrTaskStoreError):
    def __init__(
        self,
        message: str,
        *,
        job_id: str,
        reason_code: str,
        job_version: int | None = None,
        message_version: int | None = None,
    ) -> None:
        super().__init__(message)
        self.job_id = job_id
        self.reason_code = reason_code
        self.job_version = job_version
        self.message_version = message_version


class ConfirmFieldsActionConflictError(RequiredActionConflictError):
    pass


@dataclass(frozen=True, slots=True)
class OcrJobRecord:
    job_id: str
    company_id: str
    source_file_id: str
    source_channel: SourceChannel
    initiator_id: str
    task_state: TaskState
    verification_status: VerificationStatus
    job_version: int
    created_at: str
    current_job_item_id: str | None


@dataclass(frozen=True, slots=True)
class OcrProcessingDecision:
    verification_status: VerificationStatus
    required_action_type: RequiredActionType | None
    checker_message: str
    reason_codes: tuple[str, ...]
    failure_type: str | None = None


@dataclass(frozen=True, slots=True)
class PendingConfirmFieldsAction:
    job_id: str
    company_id: str
    source_file_id: str
    source_channel: SourceChannel
    job_version: int
    message_version: int
    action_token: str | None
    action_expires_at: str | None
    task_state: TaskState
    verification_status: VerificationStatus
    created_at: str


@dataclass(frozen=True, slots=True)
class PendingRequiredAction:
    job_id: str
    company_id: str
    source_file_id: str
    source_channel: SourceChannel
    job_version: int
    message_version: int
    action_token: str | None
    action_expires_at: str | None
    required_action_type: RequiredActionType
    task_state: TaskState
    verification_status: VerificationStatus
    created_at: str


@dataclass(frozen=True, slots=True)
class ConfirmFieldsResolution:
    job_id: str
    company_id: str
    source_file_id: str
    source_channel: SourceChannel
    task_state: TaskState
    verification_status: VerificationStatus
    created_at: str


@dataclass(frozen=True, slots=True)
class OcrTaskSummary:
    job_id: str
    job_type: str
    task_state: TaskState
    verification_status: VerificationStatus
    required_action_type: RequiredActionType | None
    business_ref_type: str
    business_ref_id: str
    job_version: int
    message_version: int
    action_token: str | None
    action_expires_at: str | None
    current_job_item_id: str | None
    object_version: str | None
    required_actor_role: str | None
    is_expired: bool
    is_superseded: bool
    is_stale: bool
    stale_reason: str | None
    expired_reason: str | None
    superseded_by_job_id: str | None
    cancel_requested: bool
    cancel_requested_by: str | None
    employee_resolution_payload: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class _RequiredActionErrorSet:
    not_found: type[RequiredActionNotFoundError]
    expired: type[RequiredActionNotFoundError]
    stale: type[RequiredActionNotFoundError]
    cancelled: type[RequiredActionNotFoundError]


@dataclass(frozen=True, slots=True)
class RequiredActionGuardResult:
    disposition: str
    pending_action: PendingRequiredAction | None = None
    summary: OcrTaskSummary | None = None


_GENERIC_REQUIRED_ACTION_ERRORS = _RequiredActionErrorSet(
    not_found=RequiredActionNotFoundError,
    expired=ExpiredRequiredActionError,
    stale=StaleRequiredActionError,
    cancelled=CancelledRequiredActionError,
)
_CONFIRM_FIELDS_ACTION_ERRORS = _RequiredActionErrorSet(
    not_found=ConfirmFieldsActionNotFoundError,
    expired=ExpiredConfirmFieldsActionError,
    stale=StaleConfirmFieldsActionError,
    cancelled=CancelledConfirmFieldsActionError,
)
