from __future__ import annotations

from dataclasses import dataclass
from typing import TypedDict

from keeya_domain import (
    RequestSource,
    RequiredActionType,
    TaskState,
    VerificationStatus,
)
from keeya_domain.shared import SourceChannel

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。


BANK_STATEMENT_JOB_TYPE = "bank_statement_parse"
BANK_STATEMENT_BUSINESS_REF_TYPE = "source_file"
BANK_STATEMENT_RESULT_REF_TYPE = "bank_statement_transactions"
BANK_STATEMENT_CHECKER_NAME = "bank_statement_parse_checker"
BANK_STATEMENT_CHECKER_RULE_VERSION = "bank_statement_parse_checker_v1"
BANK_STATEMENT_JOB_ITEM_KEYS: tuple[str, ...] = (
    "prepare_input",
    "parse_statement",
    "run_checker",
    "persist_candidate",
    "publish_notification",
)
BANK_STATEMENT_LEASE_TTL_SECONDS = 45
BANK_STATEMENT_ACTION_TTL_HOURS = 24
BANK_STATEMENT_REQUIRED_ROLE = "finance"
_DUPLICATE_CONTINUE_IMPORT_OUTCOME = "false_positive_continue_import"
_DUPLICATE_SKIP_IMPORT_OUTCOME = "confirmed_duplicate_skip_import"
_MARK_INVALID_OUTCOME = "mark_invalid"
_CONSUMED_ACTION_TOKENS_INPUT_KEY = "_consumed_action_tokens"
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

class BankStatementTaskStoreError(RuntimeError):
    pass


class BankStatementSourceFileNotFoundError(BankStatementTaskStoreError):
    pass


class BankStatementBankAccountNotFoundError(BankStatementTaskStoreError):
    pass


class BankStatementTaskNotFoundError(BankStatementTaskStoreError):
    pass


class BankStatementConflictError(BankStatementTaskStoreError):
    def __init__(
        self,
        *,
        reason_code: str,
        job_id: str | None = None,
        job_version: int | None = None,
        message_version: int | None = None,
        bound_bank_account_id: str | None = None,
    ) -> None:
        self.detail: dict[str, object] = {"reason_code": reason_code}
        if job_id is not None:
            self.detail["job_id"] = job_id
        if job_version is not None:
            self.detail["job_version"] = job_version
        if message_version is not None:
            self.detail["message_version"] = message_version
        if bound_bank_account_id is not None:
            self.detail["bound_bank_account_id"] = bound_bank_account_id
        super().__init__(reason_code)


@dataclass(frozen=True, slots=True)
class BankStatementSubmission:
    job_id: str
    task_state: TaskState
    is_new: bool


@dataclass(frozen=True, slots=True)
class BankStatementJobRecord:
    job_id: str
    company_id: str
    source_file_id: str
    source_channel: SourceChannel
    initiator_id: str
    task_state: TaskState
    verification_status: VerificationStatus
    created_at: str
    current_job_item_id: str | None


@dataclass(frozen=True, slots=True)
class BankStatementProcessingDecision:
    verification_status: VerificationStatus
    required_action_type: RequiredActionType | None
    checker_message: str
    reason_codes: tuple[str, ...]
    failure_type: str | None = None
    details: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class BankStatementTaskSummary:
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
    object_version: str | None
    latest_message: str | None


# 用户动作解析函数会被幂等重放、duplicate continue/skip 和 mark_invalid
# 三条路径共用。显式 TypedDict 让 mypy 知道 resolution_payload 已规范化为 Mapping，
# 避免后续 formal_result 写入时把未校验的 object 当作业务决策载体。
class ResolvedBankStatementAction(TypedDict):
    action_type: str
    resolution_outcome: str
    resolution_payload: dict[str, object]
