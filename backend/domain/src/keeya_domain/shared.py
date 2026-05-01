from enum import Enum


class ShellState(str, Enum):
    HOME = "home"
    INBOX = "inbox"
    RECORDS = "records"
    REPORTS = "reports"
    APPROVALS = "approvals"
    SETTINGS = "settings"


class TaskState(str, Enum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    REQUIRES_USER_ACTION = "requires_user_action"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class BusinessState(str, Enum):
    DRAFT = "draft"
    PROCESSING = "processing"
    PENDING_USER_ACTION = "pending_user_action"
    PENDING_SUPPLEMENTAL = "pending_supplemental"
    PENDING_FINANCE_REVIEW = "pending_finance_review"
    PENDING_OWNER_REVIEW = "pending_owner_review"
    COMPLETED = "completed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    ARCHIVED = "archived"


class RequiredActionType(str, Enum):
    UPLOAD_MATERIALS = "upload_materials"
    UPLOAD_MISSING_FILE = "upload_missing_file"
    CONFIRM_FIELDS = "confirm_fields"
    CORRECT_CLASSIFICATION = "correct_classification"
    APPROVE_REQUEST = "approve_request"
    RETURN_FOR_SUPPLEMENT = "return_for_supplement"
    RESOLVE_DUPLICATE = "resolve_duplicate"
    MARK_INVALID = "mark_invalid"
    REVIEW_REPORT_WARNING = "review_report_warning"


class VerificationStatus(str, Enum):
    PENDING = "pending"
    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"


class Channel(str, Enum):
    DESKTOP = "desktop"
    TEAM_BOT = "team_bot"
    SHARE = "share"
    SYSTEM = "system"


class SourceChannel(str, Enum):
    DESKTOP = "desktop"
    TEAM_BOT = "team_bot"
    SHARE = "share"
    SYSTEM = "system"


class DesktopSurface(str, Enum):
    DASHBOARD = "dashboard"
    INBOX = "inbox"
    OCR_REVIEW = "ocr_review"
    RECORDS = "records"
    APPROVALS = "approvals"
    REPORT_CENTER = "report_center"
    SETTINGS = "settings"


class TeamBotMode(str, Enum):
    CHAT_REPLY = "chat_reply"
    CARD_ACTION = "card_action"
    UPLOAD_ENTRY = "upload_entry"
    APPROVAL_NOTICE = "approval_notice"


class ActorType(str, Enum):
    USER = "user"
    REVIEWER = "reviewer"
    SYSTEM = "system"


class AppRole(str, Enum):
    # 中文注释：从这一轮开始，系统内外统一只使用 canonical role 值，
    # 不再向新代码继续传播历史 `sme_*` 别名。旧值的兼容解析放在 auth/policy
    # 等边界层处理，领域层只保留单一真相源。
    OWNER = "owner"
    FINANCE = "finance"
    EMPLOYEE = "employee"
    DEPARTMENT_HEAD = "department_head"
    EXTERNAL_REVIEWER = "external_reviewer"
    SYSTEM = "system"


class IndustryType(str, Enum):
    UNKNOWN = "unknown"
    RESTAURANT = "restaurant"
    SOFTWARE_SERVICES = "software_services"
    RETAIL = "retail"
    PROFESSIONAL_SERVICES = "professional_services"


class AccountingStandard(str, Enum):
    PCG_2026 = "PCG_2026"


class ReportRegime(str, Enum):
    BASE = "base"
    ABREGE = "abrege"


class EnterpriseType(str, Enum):
    MICRO = "micro"
    PETITE = "petite"
    MOYENNE = "moyenne"
    GRANDE = "grande"


class DataScope(str, Enum):
    SELF_ONLY = "self_only"
    COMPANY_ALL = "company_all"
    SUMMARY_ONLY = "summary_only"
    SHARE_LIMITED = "share_limited"
    APPROVAL_CONTEXT_ONLY = "approval_context_only"
    SYSTEM_SCOPE = "system_scope"


class LlmViewScope(str, Enum):
    NONE = "none"
    SUMMARY_ONLY = "summary_only"
    AUTHORIZED_DETAIL = "authorized_detail"
    APPROVAL_CONTEXT = "approval_context"
    SHARE_LIMITED = "share_limited"


class MaskingPolicy(str, Enum):
    NONE = "none"
    PARTIAL_MASK = "partial_mask"
    STRICT_MASK = "strict_mask"


class RequestSource(str, Enum):
    CHAT = "chat"
    BOT_CARD = "bot_card"
    PAGE_ACTION = "page_action"
    WEBHOOK = "webhook"
    SCHEDULER = "scheduler"


class PcgBalanceDirection(str, Enum):
    DEBIT = "DEBIT"
    CREDIT = "CREDIT"
    MIXED = "MIXED"


class RuleMatchField(str, Enum):
    COUNTERPARTY = "counterparty"
    DESCRIPTION = "description"
    COUNTERPARTY_OR_DESCRIPTION = "counterparty_or_description"


class RuleMatchMode(str, Enum):
    CONTAINS_ANY = "contains_any"
    CONTAINS_ALL = "contains_all"
    REGEX = "regex"


class RuleSourceScope(str, Enum):
    SYSTEM = "system"
    OPS = "ops"
    USER = "user"


class MatchStatus(str, Enum):
    UNIQUE_MATCH = "unique_match"
    MULTIPLE_CANDIDATES = "multiple_candidates"
    NO_MATCH = "no_match"
    MANUAL_MATCH = "manual_match"
    PARTIAL_MATCH = "partial_match"


class ReconciliationStatus(str, Enum):
    MATCHED = "Matched"
    PARTIAL_MATCH = "Partial_Match"
    MISSING_APPROVAL = "Missing_Approval"
    MISSING_TRANSACTION = "Missing_Transaction"
    MISSING_RECEIPT = "Missing_Receipt"


class MatchConfidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    MANUAL = "manual"


class ClassificationStatus(str, Enum):
    AUTO_CLASSIFIED = "auto_classified"
    USER_CORRECTED = "user_corrected"
    PENDING = "pending"
    CLASSIFICATION_FAILED = "classification_failed"


class ClassificationSource(str, Enum):
    INVOICE_INFERENCE = "invoice_inference"
    RULE_MEMORY = "rule_memory"
    PRESET_KEYWORD = "preset_keyword"
    INDUSTRY_OVERRIDE = "industry_override"
    LLM = "llm"
    MANUAL_CORRECTION = "manual_correction"


class AllocationDirection(str, Enum):
    OUTBOUND = "outbound"
    INBOUND = "inbound"


class AllocationMatchMode(str, Enum):
    AUTO_1_1 = "auto_1_1"
    AUTO_1_N = "auto_1_n"
    AUTO_N_1 = "auto_n_1"
    MANUAL = "manual"


class AllocationStatus(str, Enum):
    DRAFT = "draft"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"


class AccountingEventReadinessStatus(str, Enum):
    READY_FOR_ACCOUNTING_EVENT = "ready_for_accounting_event"
    PENDING_CLASSIFICATION = "pending_classification"
    PENDING_RECONCILIATION = "pending_reconciliation"
    PENDING_ALLOCATION_CONFIRMATION = "pending_allocation_confirmation"
    BLOCKED_MANUAL_REVIEW = "blocked_manual_review"


class AccountingEventType(str, Enum):
    EMPLOYEE_REIMBURSEMENT_RECOGNITION = "employee_reimbursement_recognition"
    EMPLOYEE_REIMBURSEMENT_SETTLEMENT = "employee_reimbursement_settlement"
    EXPENSE_RECOGNITION = "expense_recognition"
    SUPPLIER_SETTLEMENT = "supplier_settlement"
    REVENUE_RECOGNITION = "revenue_recognition"
    CUSTOMER_COLLECTION = "customer_collection"
    DIRECT_BANK_EXPENSE = "direct_bank_expense"
    REVERSAL_OR_ADJUSTMENT = "reversal_or_adjustment"


class AccountingEventStatus(str, Enum):
    PENDING = "pending"
    DRAFTED = "drafted"
    VALIDATED = "validated"
    POSTED = "posted"
    FAILED = "failed"
    REVERSED = "reversed"
    CANCELLED = "cancelled"


class ApprovalPostingStatus(str, Enum):
    NOT_STARTED = "not_started"
    DRAFT = "draft"
    PENDING_POSTING = "pending_posting"
    PARTIALLY_POSTED = "partially_posted"
    POSTED = "posted"
    REVERSED = "reversed"


class JournalEntryType(str, Enum):
    RECOGNITION = "recognition"
    SETTLEMENT = "settlement"
    REVERSAL = "reversal"
    ADJUSTMENT = "adjustment"


class JournalEntryStatus(str, Enum):
    DRAFT = "draft"
    PENDING_POSTING = "pending_posting"
    POSTED = "posted"
    REVERSED = "reversed"


SHELL_STATE_ORDER: tuple[str, ...] = tuple(state.value for state in ShellState)
TASK_STATE_ORDER: tuple[str, ...] = tuple(state.value for state in TaskState)
BUSINESS_STATE_ORDER: tuple[str, ...] = tuple(state.value for state in BusinessState)
REQUIRED_ACTION_TYPES: tuple[str, ...] = tuple(action.value for action in RequiredActionType)
VERIFICATION_STATUS_ORDER: tuple[str, ...] = tuple(status.value for status in VerificationStatus)
CHANNELS: tuple[str, ...] = tuple(channel.value for channel in Channel)
SOURCE_CHANNELS: tuple[str, ...] = tuple(channel.value for channel in SourceChannel)
DESKTOP_SURFACES: tuple[str, ...] = tuple(surface.value for surface in DesktopSurface)
TEAM_BOT_MODES: tuple[str, ...] = tuple(mode.value for mode in TeamBotMode)
ACTOR_TYPES: tuple[str, ...] = tuple(actor_type.value for actor_type in ActorType)
APP_ROLES: tuple[str, ...] = tuple(role.value for role in AppRole)
INDUSTRY_TYPES: tuple[str, ...] = tuple(industry.value for industry in IndustryType)
ACCOUNTING_STANDARDS: tuple[str, ...] = tuple(standard.value for standard in AccountingStandard)
ENTERPRISE_TYPES: tuple[str, ...] = tuple(enterprise.value for enterprise in EnterpriseType)
DATA_SCOPES: tuple[str, ...] = tuple(scope.value for scope in DataScope)
LLM_VIEW_SCOPES: tuple[str, ...] = tuple(scope.value for scope in LlmViewScope)
MASKING_POLICIES: tuple[str, ...] = tuple(policy.value for policy in MaskingPolicy)
REQUEST_SOURCES: tuple[str, ...] = tuple(source.value for source in RequestSource)
REPORT_REGIMES: tuple[str, ...] = tuple(regime.value for regime in ReportRegime)
PCG_BALANCE_DIRECTIONS: tuple[str, ...] = tuple(
    direction.value for direction in PcgBalanceDirection
)
RULE_MATCH_FIELDS: tuple[str, ...] = tuple(field.value for field in RuleMatchField)
RULE_MATCH_MODES: tuple[str, ...] = tuple(mode.value for mode in RuleMatchMode)
RULE_SOURCE_SCOPES: tuple[str, ...] = tuple(scope.value for scope in RuleSourceScope)
MATCH_STATUSES: tuple[str, ...] = tuple(status.value for status in MatchStatus)
RECONCILIATION_STATUSES: tuple[str, ...] = tuple(status.value for status in ReconciliationStatus)
MATCH_CONFIDENCE_LEVELS: tuple[str, ...] = tuple(level.value for level in MatchConfidence)
CLASSIFICATION_STATUSES: tuple[str, ...] = tuple(status.value for status in ClassificationStatus)
CLASSIFICATION_SOURCES: tuple[str, ...] = tuple(source.value for source in ClassificationSource)
ALLOCATION_DIRECTIONS: tuple[str, ...] = tuple(direction.value for direction in AllocationDirection)
ALLOCATION_MATCH_MODES: tuple[str, ...] = tuple(mode.value for mode in AllocationMatchMode)
ALLOCATION_STATUSES: tuple[str, ...] = tuple(status.value for status in AllocationStatus)
ACCOUNTING_EVENT_READINESS_STATUSES: tuple[str, ...] = tuple(
    status.value for status in AccountingEventReadinessStatus
)
ACCOUNTING_EVENT_TYPES: tuple[str, ...] = tuple(
    event_type.value for event_type in AccountingEventType
)
ACCOUNTING_EVENT_STATUSES: tuple[str, ...] = tuple(
    status.value for status in AccountingEventStatus
)
APPROVAL_POSTING_STATUSES: tuple[str, ...] = tuple(
    status.value for status in ApprovalPostingStatus
)
JOURNAL_ENTRY_TYPES: tuple[str, ...] = tuple(
    entry_type.value for entry_type in JournalEntryType
)
JOURNAL_ENTRY_STATUSES: tuple[str, ...] = tuple(
    status.value for status in JournalEntryStatus
)

ALLOWED_ACTIONS: tuple[str, ...] = (
    "task.view_self",
    "expense.submit",
    "expense.supplement",
    "ocr.confirm",
    "ocr.correct",
    "classification.run",
    "classification.reclassify",
    "reconciliation.run",
    "approval.approve",
    "approval.reject",
    "approval.return",
    "approval.close",
    "posting.view",
    "posting.run",
    "team.manage",
    "share.manage",
    "report.generate",
    "report.export",
    "analysis.query",
    "memory.rule_write",
)

RESERVED_ACTIONS: tuple[str, ...] = ("payment.execute",)
RESERVED_JOB_TYPES: tuple[str, ...] = ("payment_execution",)
