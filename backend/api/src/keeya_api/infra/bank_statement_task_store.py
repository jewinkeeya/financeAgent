from __future__ import annotations

# 本 facade 保持银行流水任务 store 的历史导入入口。公开 API 只补充当前
# storage blocker 所需的窄入口；少数历史命名导入（如 `bank_statement_parse_records`）
# 继续可用，避免 API、worker 和测试调用方因结构拆分产生兼容性回归。
from keeya_api.infra.bank_statement_task.actions import resolve_bank_statement_user_decision
from keeya_api.infra.bank_statement_task.models import (
    BANK_STATEMENT_BUSINESS_REF_TYPE,
    BANK_STATEMENT_RESULT_REF_TYPE,
    BankStatementBankAccountNotFoundError,
    BankStatementConflictError,
    BankStatementJobRecord,
    BankStatementProcessingDecision,
    BankStatementSourceFileNotFoundError,
    BankStatementSubmission,
    BankStatementTaskNotFoundError,
    BankStatementTaskSummary,
)
from keeya_api.infra.bank_statement_task.models import (
    BANK_STATEMENT_JOB_TYPE as BANK_STATEMENT_JOB_TYPE,
)
from keeya_api.infra.bank_statement_task.models import (
    BankStatementTaskStoreError as BankStatementTaskStoreError,
)
from keeya_api.infra.bank_statement_task.processing import apply_bank_statement_processing_decision
from keeya_api.infra.bank_statement_task.runtime import (
    get_next_queued_bank_statement_job,
    mark_bank_statement_job_failed,
    mark_bank_statement_job_running,
)
from keeya_api.infra.bank_statement_task.source_file_blocker import (
    apply_bank_statement_source_file_blocker,
    build_source_file_blocker_checker_payload,
)
from keeya_api.infra.bank_statement_task.submission import create_bank_statement_submission
from keeya_api.infra.bank_statement_task.summary import (
    count_bank_statement_candidate_records,
    get_bank_statement_task_summary,
    load_bank_statement_source_snapshot,
)
from keeya_api.infra.bank_statement_task.tables import (
    bank_statement_parse_records as bank_statement_parse_records,
)

__all__ = [
    "BANK_STATEMENT_BUSINESS_REF_TYPE",
    "BANK_STATEMENT_RESULT_REF_TYPE",
    "BankStatementBankAccountNotFoundError",
    "BankStatementConflictError",
    "BankStatementJobRecord",
    "BankStatementProcessingDecision",
    "BankStatementSourceFileNotFoundError",
    "BankStatementSubmission",
    "BankStatementTaskNotFoundError",
    "BankStatementTaskSummary",
    "apply_bank_statement_processing_decision",
    "apply_bank_statement_source_file_blocker",
    "build_source_file_blocker_checker_payload",
    "count_bank_statement_candidate_records",
    "create_bank_statement_submission",
    "get_next_queued_bank_statement_job",
    "get_bank_statement_task_summary",
    "load_bank_statement_source_snapshot",
    "mark_bank_statement_job_failed",
    "mark_bank_statement_job_running",
    "resolve_bank_statement_user_decision",
]
