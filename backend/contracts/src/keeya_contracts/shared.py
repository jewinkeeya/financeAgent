"""共享业务契约（Contract，指共享契约模型）定义。

本文件中的 `*Contract`（共享契约模型类型）全部表示“技术数据契约（Data Contract）”，
用于约束接口输入/输出结构，不表示法律合同。
"""

from typing import Literal

from keeya_contracts.auth import (
    AuthContext,
    SessionIdentifierContract,
    ShareScopeContract,
    TeamsConversationReferenceContract,
    TeamsIdentityResolutionContract,
    TeamsIdentityResolveRequestContract,
)
from keeya_contracts.base import StrictContractModel
from keeya_domain import (
    AccountingEventReadinessStatus,
    AccountingEventStatus,
    AccountingEventType,
    AccountingStandard,
    ActorType,
    AllocationDirection,
    AllocationMatchMode,
    AllocationStatus,
    AppRole,
    ApprovalPostingStatus,
    BusinessState,
    Channel,
    ClassificationSource,
    ClassificationStatus,
    DesktopSurface,
    EnterpriseType,
    JournalEntryStatus,
    JournalEntryType,
    PcgBalanceDirection,
    ReconciliationStatus,
    ReportRegime,
    RequestSource,
    RequiredActionType,
    RuleMatchField,
    RuleMatchMode,
    RuleSourceScope,
    ShellState,
    SourceChannel,
    TaskState,
    TeamBotMode,
    VerificationStatus,
)


class CompanyContract(StrictContractModel):
    id: str
    name: str
    country_code: str = "FR"


class UserContract(StrictContractModel):
    id: str
    email: str | None = None


class UserCompanyAccessContract(StrictContractModel):
    id: str
    company_id: str
    user_id: str
    role: AppRole


class SessionContract(StrictContractModel):
    id: str
    company_id: str
    actor_id: str
    actor_type: ActorType
    channel: Channel
    share_scope: ShareScopeContract | None = None


class TeamsUserBindingContract(StrictContractModel):
    id: str
    company_id: str
    user_id: str
    teams_user_id: str
    teams_tenant_id: str | None = None
    teams_object_id: str | None = None
    teams_conversation_id: str | None = None
    teams_user_name: str | None = None
    conversation_reference: TeamsConversationReferenceContract | None = None
    binding_status: str
    matched_by: str


class SettingsContract(StrictContractModel):
    """兼容保留的设置快照契约。

    运行时已经不再使用独立 `settings` 表，但前后端共享契约里仍保留
    `SettingsContract` 名称，方便老调用方逐步迁移。字段语义按当前真实实现收口
    为“公司 workspace 设置快照”，不再暴露旧 `accounting_standard / industry_type`
    双真相源。
    """

    company_id: str
    company_name: str | None = None
    main_business_code: str = "unknown"
    company_scale_code: str = "1_10"
    default_locale: str = "en-US"
    consent_agreed_at: str | None = None
    updated_at: str | None = None


class SourceFileContract(StrictContractModel):
    id: str
    company_id: str
    storage_key: str
    original_filename: str | None = None
    mime_type: str
    file_size: int
    checksum: str
    source_channel: SourceChannel
    uploader_id: str | None = None
    preview_url: str | None = None
    download_url: str | None = None


class OcrParseInvoiceRequestContract(StrictContractModel):
    source_file_id: str
    source_channel: SourceChannel
    actor_id: str
    role: str
    channel: Channel
    locale: str | None = None
    company_id: str | None = None


class OcrConfirmParsedFieldsRequestContract(StrictContractModel):
    source_file_id: str
    job_id: str
    job_version: int
    message_version: int
    action_token: str
    action_expires_at: str
    actor_id: str
    role: str
    channel: Channel
    confirmed_fields: dict[str, str | int | float | bool | None]
    override_reason: str | None = None
    locale: str | None = None
    company_id: str | None = None


class OcrMarkInvalidRequestContract(StrictContractModel):
    source_file_id: str
    job_id: str
    job_version: int
    message_version: int
    action_token: str
    action_expires_at: str
    actor_id: str
    role: str
    channel: Channel
    invalid_reason: str | None = None
    locale: str | None = None
    company_id: str | None = None


class OcrEmployeeResolutionPayloadContract(StrictContractModel):
    schema: Literal["ocr_employee_resolution_v1"] = "ocr_employee_resolution_v1"
    decision: Literal["correct", "incorrect"]
    feedback_note: str | None = None
    has_replacement: bool = False
    replacement_source_file_id: str | None = None
    outcome: Literal["finance_handoff", "replacement_submitted"]
    new_job_id: str | None = None
    resolved_at: str


class OcrEmployeeTeamActionRequestContract(StrictContractModel):
    source_file_id: str
    job_id: str
    job_item_id: str
    job_version: int
    message_version: int
    object_version: str
    action_type: RequiredActionType
    action_token: str
    action_expires_at: str
    actor_id: str
    role: str
    channel: Channel
    company_id: str
    employee_decision: Literal["correct", "incorrect"]
    feedback_note: str | None = None
    replacement_source_file_id: str | None = None
    resume_target: Literal["finance_confirm_fields", "replacement_ocr_job"]
    locale: str | None = None


class OcrRuntimeContextContract(StrictContractModel):
    actor_id: str
    company_id: str
    role: str
    channel: Channel
    source_channel: SourceChannel
    locale: str
    module_hint: str
    desktop_surface: DesktopSurface | None = None
    team_bot_mode: TeamBotMode | None = None
    surface: str | None = None
    mode: str | None = None
    task_state: TaskState
    verification_status: VerificationStatus
    requires_user_action_type: RequiredActionType | None = None
    allowed_actions: list[str]
    # 中文注释：L8 业务上下文字段。来自结构化的 company workspace / accounting profile 快照，
    # 缺失时由 prompt layer 填 unknown，不允许由模型从聊天文本或页面缓存推断。
    company_name: str | None = None
    accounting_standard: str | None = None
    base_currency: str | None = None
    tax_jurisdiction: str | None = None
    # 中文注释：L9 任务/验证上下文字段。verifier_required 与 verification_summary 来自
    # 任务执行链路 + verifier evidence 摘要；evidence_refs 只存后端可信的 id/path/hash 引用，
    # 不允许把聊天文本或模型输出当 evidence。data_status_summary 描述数据状态摘要，
    # 不等同于业务结果可信。
    verifier_required: bool | None = None
    data_status_summary: str | None = None
    verification_summary: str | None = None
    evidence_refs: list[str] = []


class OcrTaskAcceptedResponseContract(StrictContractModel):
    accepted: bool
    status: str
    job_id: str
    job_type: str
    task_state: TaskState
    verification_status: VerificationStatus
    required_action_type: RequiredActionType | None = None
    business_ref_type: str
    business_ref_id: str
    job_version: int = 1
    message_version: int = 1
    action_token: str | None = None
    action_expires_at: str | None = None
    message: str
    context_summary: OcrRuntimeContextContract


class OcrConfirmParsedFieldsResponseContract(StrictContractModel):
    accepted: bool
    status: str
    job_id: str
    job_type: str
    task_state: TaskState
    verification_status: VerificationStatus
    required_action_type: RequiredActionType | None = None
    business_ref_type: str
    business_ref_id: str
    job_version: int = 1
    message_version: int = 1
    action_token: str | None = None
    action_expires_at: str | None = None
    message: str
    context_summary: OcrRuntimeContextContract


class OcrTaskSummaryResponseContract(StrictContractModel):
    job_id: str
    job_type: str
    task_state: TaskState
    verification_status: VerificationStatus
    required_action_type: RequiredActionType | None = None
    business_ref_type: str
    business_ref_id: str
    job_version: int = 1
    message_version: int = 1
    action_token: str | None = None
    action_expires_at: str | None = None
    current_job_item_id: str | None = None
    object_version: str | None = None
    required_actor_role: str | None = None
    is_expired: bool = False
    is_superseded: bool = False
    is_stale: bool = False
    stale_reason: str | None = None
    expired_reason: str | None = None
    superseded_by_job_id: str | None = None
    employee_resolution_payload: OcrEmployeeResolutionPayloadContract | None = None


class TelemetryEventContract(StrictContractModel):
    event_id: str
    event_type: str
    occurred_at: str
    company_ref: str
    role: str
    channel: Channel
    module: str
    job_id: str
    business_ref_type: str
    business_ref_id: str
    tool_name: str | None = None
    task_state: TaskState
    verification_status: VerificationStatus
    required_action_type: RequiredActionType | None = None
    prompt_id: str | None = None
    prompt_version: str | None = None
    prompt_path: str | None = None
    module_hint: str | None = None
    prompt_status: str | None = None
    latency_ms: int | None = None
    model_version: str | None = None
    token_in: int | None = None
    token_out: int | None = None
    reason_code: str | None = None
    error_code: str | None = None
    reason_codes: list[str] | None = None
    failure_type: str | None = None


class BankAccountContract(StrictContractModel):
    id: str
    company_id: str
    display_name: str
    enterprise_type: EnterpriseType | None = None
    country_code: str = "FR"


class JobContract(StrictContractModel):
    id: str
    company_id: str
    job_type: str
    initiator_id: str
    task_state: TaskState
    verification_status: VerificationStatus = VerificationStatus.PENDING
    source_channel: SourceChannel
    business_ref_type: str
    business_ref_id: str
    required_actor_role: str | None = None
    required_actor_ref: str | None = None
    job_version: int = 1
    dedupe_key: str | None = None
    latest_message: str | None = None
    deadline_at: str | None = None
    expire_at: str | None = None
    attempt_count: int = 0
    max_attempts: int = 3
    retryable: bool = True
    cancel_requested: bool = False
    cancel_requested_by: str | None = None
    superseded_by_job_id: str | None = None
    timeout_reason: str | None = None
    failure_reason: str | None = None
    expired_reason: str | None = None
    current_job_item_id: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


class JobItemContract(StrictContractModel):
    id: str
    job_id: str
    item_key: str
    seq_no: int
    task_state: TaskState
    job_version: int
    attempt_count: int = 0
    max_attempts: int = 3
    retryable: bool = True
    blocked_action_type: RequiredActionType | None = None
    action_token: str | None = None
    action_expires_at: str | None = None
    resume_target: str | None = None
    lease_owner: str | None = None
    lease_expires_at: str | None = None
    heartbeat_at: str | None = None
    last_error: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


class WorkItemContract(StrictContractModel):
    id: str
    company_id: str
    job_id: str | None = None
    object_type: str
    object_id: str
    shell_state: ShellState
    business_state: BusinessState
    required_action_type: RequiredActionType | None = None
    assignee_user_id: str | None = None
    assignee_role: str | None = None
    summary: str | None = None
    deeplink_url: str | None = None
    deadline_at: str | None = None
    closed_at: str | None = None


class NotificationContract(StrictContractModel):
    id: str
    company_id: str
    job_id: str
    recipient_id: str
    channel: Channel
    event_type: str
    job_type: str
    task_state: TaskState
    object_type: str
    object_id: str
    message_version: int = 1
    summary: str
    required_actor_role: str | None = None
    next_action: str | None = None
    deeplink_url: str | None = None
    deadline_at: str | None = None
    dedupe_key: str


class NotificationLogContract(StrictContractModel):
    id: str
    notification_id: str
    delivery_status: str
    dedupe_key: str
    delivery_attempt: int = 1
    delivered_at: str | None = None
    error_code: str | None = None


class AuditLogContract(StrictContractModel):
    id: str
    company_id: str
    actor_id: str
    actor_role: str | None = None
    action: str
    object_type: str
    object_id: str
    request_source: RequestSource
    job_id: str | None = None
    reason: str | None = None


class InvoiceContract(StrictContractModel):
    id: str
    company_id: str
    source_file_id: str
    verification_status: VerificationStatus = VerificationStatus.PENDING
    confirmation_status: str = "pending"
    supplier_name: str | None = None
    invoice_number: str | None = None
    invoice_date: str | None = None
    invoice_amount_minor: int | None = None
    currency: str = "EUR"
    suggested_category_id: str | None = None
    suggested_pcg_code: str | None = None
    line_items_json: list[dict[str, object]] | None = None
    ocr_confidence: float | None = None
    invoice_status: str = "pending_confirmation"


class TransactionContract(StrictContractModel):
    id: str
    company_id: str
    bank_account_id: str
    source_file_id: str | None = None
    booked_at: str
    amount_minor: int
    currency: str = "EUR"
    counterparty_name: str | None = None
    description: str | None = None
    bank_reference: str | None = None
    reconciliation_status: str = "pending"
    original_currency: str | None = None
    original_amount_minor: int | None = None


class ClassificationContract(StrictContractModel):
    id: str
    company_id: str
    transaction_id: str
    invoice_id: str | None = None
    pcg_code: str | None = None
    pcg_name_fr: str | None = None
    pcg_name_en: str | None = None
    classification_status: ClassificationStatus = ClassificationStatus.PENDING
    reconciliation_status: ReconciliationStatus | None = None
    confidence: float | None = None
    source: ClassificationSource | None = None
    reasoning: str | None = None
    matched_rule_id: str | None = None
    industry_type: str | None = None
    created_by: str = "system"
    version_no: int = 1
    status: str = "pending"


class ReconciliationLinkContract(StrictContractModel):
    id: str
    company_id: str
    transaction_id: str
    invoice_id: str | None = None
    approval_ticket_id: str | None = None
    status: str = "pending"


class ApprovalTicketContract(StrictContractModel):
    """审批单主对象。

    术语说明：这里的 ticket 指“审批单”，可类比业务里的工单/单据条目，
    表示一次审批流程实例，不是车票。

    它对应审批主表上的稳定字段集合，只表达当前票据主状态与关键追溯锚点；
    风险标签、缺失字段、resume_node 等运行时上下文会通过详情接口里的
    `workflow_context` 单独外显，不在这里扩成第二套主真相。
    """

    id: str
    company_id: str
    ticket_type: str
    source_doc_id: str
    status: str
    current_node: str | None = None
    applicant_id: str | None = None
    amount_minor: int
    currency: str = "EUR"
    source_channel: SourceChannel
    counterparty_name: str | None = None
    expected_date: str | None = None
    due_date: str | None = None
    external_reference: str | None = None
    evidence_source_file_ids: list[str] | None = None
    matched_transaction_id: str | None = None
    reconciliation_status: str | None = None
    match_score: int | None = None
    match_source: str | None = None
    manual_payment_ref: str | None = None
    ticket_version: int = 1


ApprovalListScope = Literal[
    "all", "action_required", "submitted_by_me", "reviewed_by_me", "draft"
]


class ApprovalTicketListItemContract(StrictContractModel):
    """审批列表单行摘要。

    AI 编辑注释：列表页只承载查找、筛选和跳转详情，不承载审批动作本身。
    因此这里把用户与审批单的关系、材料/风险计数和更新时间作为摘要字段，
    但不把规则命中详情、评论和状态迁移展开到列表接口，避免绕过详情页决策上下文。
    """

    ticket: ApprovalTicketContract
    # 中文注释：列表页使用的可读标题/申请人/用途摘要由后端 read model 统一裁剪，
    # 避免前端把 source_doc_id、applicant_id 等技术标识误当成用户可见文案。
    title: str | None = None
    applicant_label: str | None = None
    purpose: str | None = None
    requires_action: bool = False
    submitted_by_me: bool = False
    reviewed_by_me: bool = False
    # 最后一次业务审批决策；closed 状态下列表用它区分 Approved & closed / Reject & closed。
    terminal_decision: Literal["approved", "rejected"] | None = None
    evidence_count: int = 0
    rule_hit_count: int = 0
    latest_action_at: str | None = None
    created_at: str
    updated_at: str
    detail_href: str


class ApprovalTicketListResponseContract(StrictContractModel):
    """审批列表分页响应。"""

    scope: ApprovalListScope = "all"
    items: list[ApprovalTicketListItemContract]
    count: int
    total: int
    page: int
    page_size: int


class ApprovalActionLogContract(StrictContractModel):
    """审批动作日志单行契约。"""

    id: str
    company_id: str
    ticket_id: str
    node_code: str
    approver_id: str | None = None
    action: str
    comment: str | None = None
    acted_at: str


class ApprovalRuleHitContract(StrictContractModel):
    """审批规则命中或工作流上下文快照契约。"""

    id: str
    company_id: str
    ticket_id: str
    rule_code: str
    hit_result: str
    reason: str | None = None
    snapshot_json: dict[str, object]


class _ApprovalSubmitBaseRequestContract(StrictContractModel):
    """审批提交请求的共享骨架。

    这里聚合了 PRD09/16 直接相关的提交字段：
    - 审批基础信息；
    - 对账/匹配状态；
    - 风险标签与 owner 审批阈值；
    - 后续 posting bridge 需要的交易引用。
    """

    ticket_id: str
    source_doc_id: str
    amount_minor: int
    currency: str = "EUR"
    locale: str | None = None
    source_channel: SourceChannel | None = None
    applicant_id: str | None = None
    verification_status: VerificationStatus = VerificationStatus.PENDING
    missing_fields: list[str] | None = None
    risk_tags: list[str] | None = None
    is_first_payee: bool | None = None
    is_account_changed: bool | None = None
    has_budget_anomaly: bool | None = None
    requires_department_review: bool | None = None
    owner_approval_amount_limit: int | None = None
    owner_approval_risk_tags: list[str] | None = None
    counterparty_name: str | None = None
    expected_date: str | None = None
    due_date: str | None = None
    external_reference: str | None = None
    evidence_source_file_ids: list[str] | None = None
    matched_transaction_id: str | None = None
    reconciliation_status: str | None = None
    match_score: int | None = None
    match_source: str | None = None
    manual_payment_ref: str | None = None
    purpose_description: str | None = None


class ApprovalSubmitExpenseRequestContract(_ApprovalSubmitBaseRequestContract):
    """报销提交请求契约。"""


class ApprovalSubmitExternalServicePurchaseRequestContract(_ApprovalSubmitBaseRequestContract):
    """外部服务购买提交请求契约。"""

    # 外采申请材料等效于先提交供应商/用途/金额等基础字段，再提交合同、报价和收款账户字段。
    payee_account_number: str | None = None
    payee_bank_code: str | None = None
    contract_ref: str | None = None
    quote_ref: str | None = None
    service_type: str | None = None


class ApprovalSubmitCustomerCollectionRequestContract(_ApprovalSubmitBaseRequestContract):
    """回款审批提交请求契约。

    回款审批关注客户回款、到账凭证、应收匹配与核销协作。
    counterparty_name 在此上下文对应「客户名」；
    expected_date 对应「预计回款日」。
    """

    # 中文注释：应收单据编号与 external_reference 互不替代；
    # external_reference 保留为通用外部参考号。
    receivable_ref: str | None = None
    # 中文注释：到账流水号由会计从对公账户核实后回填。
    collection_bank_ref: str | None = None
    # 中文注释：关联应收发票 ID，用于回款与应收的匹配追溯。
    matched_invoice_ids: list[str] | None = None


class ApprovalDraftIntakeRequestContract(StrictContractModel):
    """从 confirmed OCR evidence 创建审批草稿的请求契约。

    `approval_intent` 只接受受控枚举，避免把聊天文本或 prompt 自由输出
    直接当成审批类型真相源。
    `source_file_id` 是主凭证；`source_file_ids` 可携带同一报销草稿的多张发票，
    例如 `source_file_id="file_a"` 且 `source_file_ids=["file_a", "file_b"]`。
    """

    source_file_id: str
    source_file_ids: list[str] | None = None
    # 中文注释：同一 source_file 的去重仍由上传层 checksum 负责；
    # 这里的实例键只限定“同一用户消息/同一审批请求”的 draft 幂等范围。
    approval_request_instance_id: str | None = None
    approval_intent: Literal["expense", "external_service_purchase", "customer_collection"]
    purpose_description: str | None = None
    locale: str | None = None


class ApprovalSubmitDraftRequestContract(StrictContractModel):
    """提交审批草稿的请求契约。"""

    ticket_version: int
    purpose_description: str | None = None
    amount_minor: int | None = None


class ApprovalSupplementRequestContract(StrictContractModel):
    """补件请求契约。"""

    supplement_items: list[str]
    evidence_source_file_ids: list[str] | None = None
    # 中文注释：退回补件时申请人可同步修正金额、用途，并用版本号防止覆盖审批人刚看的材料版本。
    purpose_description: str | None = None
    amount_minor: int | None = None
    ticket_version: int | None = None


class ApprovalApproveRequestContract(StrictContractModel):
    """审批通过请求契约。"""

    comment: str | None = None
    ticket_version: int | None = None


class ApprovalRejectRequestContract(StrictContractModel):
    """审批驳回请求契约。"""

    comment: str | None = None
    ticket_version: int | None = None


class ApprovalReturnRequestContract(StrictContractModel):
    """退回补件请求契约。"""

    comment: str | None = None
    missing_fields: list[str] | None = None
    # 中文注释：不传时保持默认退回申请人补件；传 department_review 时用于财务退回部门负责人复审。
    return_target_node: Literal["applicant_supplement", "department_review"] | None = None
    ticket_version: int | None = None


class ApprovalCloseRequestContract(StrictContractModel):
    """审批归档请求契约。"""

    comment: str | None = None


class ApprovalStateTransitionContract(StrictContractModel):
    """审批状态与节点迁移结果。"""

    from_status: str | None = None
    to_status: str
    from_node: str | None = None
    to_node: str | None = None


class ApprovalNotificationPlanContract(StrictContractModel):
    """审批工作流产出的通知计划。

    这里保存的是“计划发送给谁、通过什么通道、对应什么事件”，而不是投递结果真相。
    邮件/消息通道的最终送达与失败重试仍属于基础设施层行为。
    """

    notification_id: str
    ticket_id: str
    event_type: str
    channel: str
    receiver: str
    status: str
    retry_count: int = 0
    sent_at: str
    summary: str
    ticket_type: str | None = None
    amount_minor: int | None = None
    currency: str | None = None
    current_status: str | None = None
    handler_id: str | None = None
    handled_at: str | None = None
    next_action: str | None = None
    locale: str | None = None


class ApprovalWorkflowResponseContract(StrictContractModel):
    """审批动作执行后的统一响应骨架。"""

    message: str
    result_status: str
    ticket: ApprovalTicketContract
    state_transition: ApprovalStateTransitionContract | None = None
    action_log: ApprovalActionLogContract | None = None
    rule_hits: list[ApprovalRuleHitContract] = []
    notifications: list[ApprovalNotificationPlanContract] = []


class ApprovalDraftIntakeResponseContract(StrictContractModel):
    """审批草稿创建/更新响应契约。"""

    accepted: bool
    message: str
    ticket: ApprovalTicketContract
    workflow_context: dict[str, object]


class ApprovalTicketDetailResponseContract(StrictContractModel):
    """审批详情响应。

    除审批单主对象外，还会带上动作日志、规则命中与最近一次工作流上下文快照，
    用于解释“当前为什么停在这个节点、后续还缺什么”。
    """

    ticket: ApprovalTicketContract
    action_logs: list[ApprovalActionLogContract]
    rule_hits: list[ApprovalRuleHitContract]
    workflow_context: dict[str, object] | None = None


class ReportIssueContract(StrictContractModel):
    """报表 warning/error 的共享骨架。

    这里故意不引入新的 domain enum。当前阶段 reporting backend 还在 foundation 写集，
    codegen 只需要保证 Python/TypeScript 两侧都能稳定表达：
    1. 机器可判定的 `code`
    2. 面向调用方展示的 `message`
    3. 轻量 `severity`

    后续 runtime 可以在不破坏 additive contract（无官方全称，这里指“只增不破坏的契约扩展方式”）
    的前提下继续细化 code 集合。
    """

    code: str
    message: str
    severity: str
    field: str | None = None


class TraceReferenceContract(StrictContractModel):
    """报表追溯锚点的最小共享结构。

    `report_artifacts` 只保存“本次生成引用到了哪些业务锚点”，不反向承担底层
    approval/posting/reconciliation 的真相源，因此这里只保留 ref_type/ref_id/label。
    """

    ref_type: str
    ref_id: str
    label: str | None = None


class ReportExportFileContract(StrictContractModel):
    """导出文件元数据契约。

    foundation 阶段只冻结“可追溯导出结果”的字段集合，不约束具体文件存储实现，
    这样后续接 S3、本地文件或对象存储时不需要重写
    shared contract（共享导出元数据契约）。
    """

    export_id: str
    export_format: str
    file_name: str
    mime_type: str
    storage_key: str | None = None
    download_url: str | None = None
    checksum: str | None = None
    size_bytes: int | None = None
    generated_at: str | None = None


class ReportArtifactContract(StrictContractModel):
    """已生成报表快照的正式产物基础对象。

    这个对象代表 `report_artifacts` 单行记录的共享视图：
    - 它保存当次生成的结构化快照、warning/error、追溯引用和导出元数据；
    - 它不是底层 ledger/classification 的计算真相源；
    - 它也不是完整 API response，因此不会携带 router/status wrapper 等外围字段。
    """

    id: str
    company_id: str
    report_type: str
    period_key: str
    period_from: str
    period_to: str
    requested_template: str | None = None
    template_used: str
    report_family: str = "operating"
    strict_mode: bool = False
    source_mode: str
    source_version: str
    trace_version: int = 1
    version_no: int = 1
    verification_status: VerificationStatus = VerificationStatus.PENDING
    snapshot_json: dict[str, object] = {}
    warnings: list[ReportIssueContract] = []
    errors: list[ReportIssueContract] = []
    disclaimer: str | None = None
    trace_refs: list[TraceReferenceContract] = []
    exports: list[ReportExportFileContract] = []
    # `is_finalized` 用于区分“预览结果”和“正式定稿版本”。
    # - `True`：该 artifact 已正式落库，可在历史列表/detail/export metadata 中追溯；
    # - `False`：仅为本次会话预览结果，不应被当作不可变正式版本引用。
    is_finalized: bool = True
    generated_at: str | None = None


class ReportGenerateRequestContract(StrictContractModel):
    """报表生成请求契约。

    这里刻意不暴露 `enterprise_type` / `report_regime`：
    - `enterprise_type` 必须继续来自 `bank_accounts` 主真相源；
    - `report_regime` 只能作为 profile metadata，不能被调用方拿来劫持模板路由。
    """

    report_type: str
    # `export_format` 用于声明“本次生成默认导出的文件格式”：
    # - 未传时默认 `pdf`；
    # - 当前支持 `pdf` / `xlsx`，非法值由 application service 返回 422。
    export_format: str = "pdf"
    requested_template: str | None = None
    report_family: str = "operating"
    strict_mode: bool = False
    period_from: str | None = None
    period_to: str | None = None
    # `compare_previous=True` 表示在同一次生成里附带“前期等价区间”对比数据。
    # 默认 `False` 以保持历史调用方行为不变；调用方显式传 true 时，后端才会追加
    # comparison 节点并在前期不可用时返回结构化 warning。
    compare_previous: bool = False
    # Demo 口径下默认 `finalize=False`，即“先预览不落正式版本”。
    # 只有调用方显式传 `finalize=True` 时，后端才会写入 report_artifacts 作为定稿版本。
    finalize: bool = False


class ReportGenerateResponseContract(StrictContractModel):
    """报表生成响应的最小共享骨架。

    foundation 阶段先冻结 artifacts/warnings/errors/disclaimer 这几个调用面最容易分叉的字段，
    后续 runtime 再在不破坏该骨架的前提下追加计算结果摘要。
    """

    status: str
    artifacts: list[ReportArtifactContract]
    warnings: list[ReportIssueContract] = []
    errors: list[ReportIssueContract] = []
    disclaimer: str | None = None


class ReportArtifactListItemContract(StrictContractModel):
    """报表历史列表单项。

    列表项与 detail 都复用同一个 artifact 基础对象，避免 TS/Python 在字段裁剪上
    先天失配；列表特有的展示标题由上层运行时按需补充。
    """

    artifact: ReportArtifactContract
    title: str | None = None
    subtitle: str | None = None


class ReportArtifactListResponseContract(StrictContractModel):
    """报表历史列表响应。"""

    items: list[ReportArtifactListItemContract]
    total: int


class ReportArtifactDetailResponseContract(StrictContractModel):
    """报表详情响应。"""

    artifact: ReportArtifactContract


class ReportArtifactExportMetadataResponseContract(StrictContractModel):
    """导出元数据响应。

    该响应单独存在，是为了给后续 export metadata API 一个稳定
    contract（导出元数据响应契约），而不是让调用方直接解 `snapshot_json`
    或在 list/detail 响应里到处找导出字段。
    """

    artifact_id: str
    exports: list[ReportExportFileContract]


class AnalysisQueryLogContract(StrictContractModel):
    id: str
    company_id: str
    actor_id: str
    question_hash: str
    request_source: RequestSource
    guardrail_status: str


class PcgCategoryContract(StrictContractModel):
    pcg_code: str
    pcg_class: int
    accounting_standard: AccountingStandard = AccountingStandard.PCG_2026
    chart_version: str
    label_fr: str
    label_en: str | None = None
    label_zh: str | None = None
    display_name_sme: str
    display_name_fr: str
    display_name_en: str | None = None
    display_name_zh: str | None = None
    balance_direction: PcgBalanceDirection | None = None
    needs_invoice: bool = True
    industry_scope: list[str]
    report_bucket: str | None = None
    allow_manual_classification: bool = True
    legal_ref: str | None = None
    icon: str | None = None
    color: str | None = None
    is_active: bool = True


class PcgCategoryListItemContract(StrictContractModel):
    pcg_code: str
    display_name: str
    label: str
    icon: str | None = None
    color: str | None = None
    balance_direction: PcgBalanceDirection | None = None
    needs_invoice: bool
    report_bucket: str | None = None
    allow_manual_classification: bool = True


class PcgCategoryListResponseContract(StrictContractModel):
    items: list[PcgCategoryListItemContract]
    total: int


class CompanyAccountingProfileContract(StrictContractModel):
    company_id: str
    country_code: str = "FR"
    accounting_standard: AccountingStandard = AccountingStandard.PCG_2026
    chart_version: str
    report_regime: ReportRegime
    industry_type: str
    functional_currency: str = "EUR"
    fiscal_year_start: str
    notes: str | None = None
    is_active: bool = True


class PresetKeywordRuleContract(StrictContractModel):
    rule_id: str
    rule_name: str
    keywords: list[str]
    match_field: RuleMatchField
    match_mode: RuleMatchMode
    default_pcg_code: str
    confidence: float
    priority: int
    source_scope: RuleSourceScope
    notes: str | None = None
    is_active: bool = True


class PresetKeywordRuleOverrideContract(StrictContractModel):
    id: str
    rule_id: str
    industry_type: str
    override_pcg_code: str
    confidence_override: float | None = None
    priority_override: int | None = None
    override_reason: str | None = None


class InvoiceTransactionMatchContract(StrictContractModel):
    id: str
    company_id: str
    approval_ticket_id: str | None = None
    invoice_id: str | None = None
    transaction_id: str | None = None
    batch_id: str | None = None
    match_status: str
    reconciliation_status: ReconciliationStatus
    score: float | None = None
    match_confidence: str | None = None
    match_source: str | None = None
    candidate_rank: int | None = None
    collision_group_key: str | None = None
    notes: str | None = None


class ReconciliationAllocationContract(StrictContractModel):
    id: str
    allocation_group_id: str
    company_id: str
    source_object_type: str
    source_object_id: str
    source_line_id: str | None = None
    approval_ticket_id: str | None = None
    invoice_id: str | None = None
    source_file_id: str | None = None
    bank_transaction_id: str
    allocated_amount_minor: int
    currency: str = "EUR"
    allocation_direction: AllocationDirection
    allocated_pcg_code: str | None = None
    allocation_basis: str | None = None
    match_mode: AllocationMatchMode
    match_evidence_json: dict[str, object] | None = None
    confidence: float | None = None
    confirmed_by: str | None = None
    confirmed_at: str | None = None
    status: AllocationStatus


class TransactionListItemContract(StrictContractModel):
    id: str
    booked_at: str
    amount_minor: int
    currency: str
    counterparty_name: str | None = None
    description: str | None = None
    bank_reference: str | None = None
    reconciliation_status: str
    classification_status: ClassificationStatus | None = None
    pcg_code: str | None = None
    source: ClassificationSource | None = None
    confidence: float | None = None
    approval_ticket_id: str | None = None
    match_status: str | None = None
    match_score: float | None = None
    match_confidence: str | None = None
    match_source: str | None = None
    allocation_group_id: str | None = None
    allocation_status: AllocationStatus | None = None
    allocation_confidence: float | None = None
    candidate_count: int | None = None


class TransactionListResponseContract(StrictContractModel):
    items: list[TransactionListItemContract]
    total: int


class ManualClassificationUpsertRequestContract(StrictContractModel):
    pcg_code: str
    reasoning: str | None = None
    apply_to_future: bool = False


class ManualClassificationUpsertResponseContract(StrictContractModel):
    transaction_id: str
    pcg_code: str
    classification_status: ClassificationStatus
    source: ClassificationSource
    confidence: float
    version_no: int
    # 人工修正成功后，如果命中了“受影响报表自动重算”规则，这里返回新生成的 artifact id。
    # 前端可以用这个列表做画布刷新；为空表示本次修正没有命中可自动重算的报表。
    refreshed_report_artifact_ids: list[str] = []


class MatchInvoiceRequestContract(StrictContractModel):
    company_id: str
    approval_ticket_id: str | None = None
    transaction_id: str | None = None
    batch_mode: bool = False


class MatchInvoiceItemContract(StrictContractModel):
    approval_ticket_id: str | None = None
    invoice_id: str | None = None
    transaction_id: str | None = None
    allocation_group_id: str | None = None
    match_status: str
    reconciliation_status: ReconciliationStatus
    score: float | None = None
    allocation_status: AllocationStatus | None = None
    policy_warning: str | None = None


class MatchInvoiceResponseContract(StrictContractModel):
    company_id: str
    batch_id: str
    matched_count: int
    unmatched_count: int
    items: list[MatchInvoiceItemContract]
class ManualReconciliationAllocationLineContract(StrictContractModel):
    approval_ticket_id: str
    source_line_id: str | None = None
    invoice_id: str | None = None
    source_file_id: str | None = None
    bank_transaction_id: str
    allocated_amount_minor: int
    currency: str = "EUR"
    allocation_direction: AllocationDirection
    allocated_pcg_code: str | None = None
    apply_pcg_to_future: bool = False

class ManualReconciliationAllocationCandidateContract(StrictContractModel):
    approval_ticket_id: str
    ticket_type: str
    title: str | None = None
    counterparty_name: str | None = None
    amount_minor: int
    currency: str = "EUR"
    expected_date: str | None = None
    due_date: str | None = None
    reconciliation_status: str | None = None
    detail_href: str
    voucher_lines: list[dict[str, object]] = []

class ManualReconciliationTransactionAllocationRequestContract(StrictContractModel):
    reasoning: str | None = None
    lines: list[ManualReconciliationAllocationLineContract]


class ManualReconciliationAllocationRequestContract(StrictContractModel):
    company_id: str
    allocation_group_id: str
    reasoning: str | None = None
    lines: list[ManualReconciliationAllocationLineContract]


class ManualReconciliationAllocationResponseContract(StrictContractModel):
    company_id: str
    allocation_group_id: str
    status: AllocationStatus
    reconciliation_status: ReconciliationStatus
    items: list[ReconciliationAllocationContract]


class ManualReconciliationTransactionAllocationDraftResponseContract(StrictContractModel):
    company_id: str
    transaction_id: str
    allocation_group_id: str
    existing_lines: list[ReconciliationAllocationContract]
    candidates: list[ManualReconciliationAllocationCandidateContract]


class RunClassificationRequestContract(StrictContractModel):
    company_id: str
    period_from: str
    period_to: str


class ClassificationRunItemContract(StrictContractModel):
    transaction_id: str
    pcg_code: str | None = None
    classification_status: ClassificationStatus
    source: ClassificationSource | None = None
    confidence: float | None = None
    accounting_event_readiness_status: AccountingEventReadinessStatus
    reason_codes: list[str]


class ClassificationRunResponseContract(StrictContractModel):
    company_id: str
    classified_count: int
    failed_count: int
    ready_for_accounting_event_count: int
    items: list[ClassificationRunItemContract]


class DashboardSummaryContract(StrictContractModel):
    company_id: str
    pending_classification_count: int
    low_confidence_count: int
    pending_reconciliation_count: int
    ready_for_accounting_event_count: int


class PostingPrepareRequestContract(StrictContractModel):
    """正式过账准备请求。

    当前只允许二选一地从 `approval_ticket_id` 或 `transaction_id` 进入，
    以便 service 层明确选择 approval-backed 或 direct-bank-expense 主链。
    """

    company_id: str
    approval_ticket_id: str | None = None
    transaction_id: str | None = None
    force_rebuild: bool = False


class PreparedAccountingEventContract(StrictContractModel):
    """prepare 阶段对外暴露的会计事件摘要。"""

    event_id: str
    event_type: AccountingEventType
    scenario_code: str
    status: AccountingEventStatus
    source_id: str
    idempotency_key: str


class PostingPrepareResponseContract(StrictContractModel):
    """过账准备响应。

    当 `skipped_reason_codes` 非空时，表示当前还不满足正式过账前置条件；
    调用方应优先处理原因码，而不是直接重试 run。
    """

    company_id: str
    posting_status: ApprovalPostingStatus | None = None
    posting_link_id: str | None = None
    prepared_events: list[PreparedAccountingEventContract]
    skipped_reason_codes: list[str] = []


class PostingRunRequestContract(StrictContractModel):
    """正式过账执行请求。"""

    company_id: str
    approval_ticket_id: str | None = None
    transaction_id: str | None = None
    force_rebuild: bool = False


class PostingRunResponseContract(StrictContractModel):
    """正式过账执行响应。"""

    company_id: str
    posting_status: str
    event_ids: list[str]
    posted_entry_ids: list[str]
    skipped_reason_codes: list[str] = []


class CollectionRevenueLinkUpsertRequestContract(StrictContractModel):
    """财务人工维护 collection/revenue bridge 的写入请求。"""

    company_id: str
    collection_ticket_id: str
    revenue_ticket_id: str
    link_type: str = "manual"
    notes: str | None = None


class CollectionRevenueBridgeLinkContract(StrictContractModel):
    """桥接层单行事实，只保留 ticket-pair 追溯信息。"""

    link_id: str
    collection_ticket_id: str
    revenue_ticket_id: str
    link_type: str
    linked_by: str | None = None
    linked_at: str | None = None
    notes: str | None = None


class CollectionRevenueBridgeTraceabilityContract(StrictContractModel):
    """`GET /api/posting/links/{ticket_id}` 上的 bridge 外显载荷。

    这个 contract（bridge 追溯响应契约）只回答“当前 ticket 是否属于 bridge
    适用范围，以及有哪些 bridge rows”。
    amount、allocation group 和 posting refs 继续由既有真相源负责，因此这里明确不复制。
    """

    applicable: bool
    ticket_role: Literal["collection", "revenue"]
    status: Literal["linked", "missing"]
    warning_codes: list[str] = []
    links: list[CollectionRevenueBridgeLinkContract] = []


class ApprovalPostingLinkResponseContract(StrictContractModel):
    """审批单到正式过账链路的追溯响应。

    这里集中暴露：
    - 审批单当前 posting_status；
    - recognition / settlement 事件与凭证引用；
    - payment execution ref、bank reference；
    - collection-revenue bridge 追溯信息。
    它是查询聚合视图，不替代底层 event/journal 真相源。
    """

    link_id: str
    company_id: str
    ticket_id: str
    ticket_type: str
    allocation_group_id: str | None = None
    payment_execution_ref: str | None = None
    payment_export_batch_no: str | None = None
    approval_display_ref: str | None = None
    bank_reference_json: dict[str, object] | None = None
    posting_status: ApprovalPostingStatus
    posting_refs: dict[str, object]
    last_posted_at: str | None = None
    collection_revenue_bridge: CollectionRevenueBridgeTraceabilityContract | None = None


class JournalLineResponseContract(StrictContractModel):
    """凭证分录行响应。"""

    line_id: str
    line_no: int
    pcg_code: str
    debit_amount_minor: int
    credit_amount_minor: int
    description: str | None = None
    ticket_id: str | None = None
    invoice_id: str | None = None
    bank_transaction_id: str | None = None
    allocation_group_id: str | None = None


class JournalEntryResponseContract(StrictContractModel):
    """正式凭证详情响应。"""

    entry_id: str
    company_id: str
    source_event_id: str
    entry_no: str
    entry_date: str
    entry_type: JournalEntryType
    status: JournalEntryStatus
    description: str | None = None
    reversal_of_entry_id: str | None = None
    total_debit_minor: int
    total_credit_minor: int
    is_balanced: bool
    posted_at: str | None = None
    lines: list[JournalLineResponseContract]


__all__ = [
    "AnalysisQueryLogContract",
    "ApprovalActionLogContract",
    "ApprovalApproveRequestContract",
    "ApprovalCloseRequestContract",
    "ApprovalDraftIntakeRequestContract",
    "ApprovalDraftIntakeResponseContract",
    "ApprovalNotificationPlanContract",
    "CollectionRevenueLinkUpsertRequestContract",
    "CollectionRevenueBridgeLinkContract",
    "CollectionRevenueBridgeTraceabilityContract",
    "ApprovalRejectRequestContract",
    "ApprovalPostingLinkResponseContract",
    "ApprovalReturnRequestContract",
    "ApprovalRuleHitContract",
    "ApprovalStateTransitionContract",
    "ApprovalSubmitExpenseRequestContract",
    "ApprovalSubmitExternalServicePurchaseRequestContract",
    "ApprovalSubmitCustomerCollectionRequestContract",
    "ApprovalSubmitDraftRequestContract",
    "ApprovalSupplementRequestContract",
    "ApprovalListScope",
    "ApprovalTicketContract",
    "ApprovalTicketDetailResponseContract",
    "ApprovalTicketListItemContract",
    "ApprovalTicketListResponseContract",
    "ApprovalWorkflowResponseContract",
    "AuditLogContract",
    "AuthContext",
    "BankAccountContract",
    "ClassificationContract",
    "CompanyContract",
    "InvoiceContract",
    "JobContract",
    "JobItemContract",
    "JournalEntryResponseContract",
    "JournalLineResponseContract",
    "ManualReconciliationAllocationCandidateContract",
    "ManualReconciliationAllocationLineContract",
    "ManualReconciliationAllocationRequestContract",
    "ManualReconciliationAllocationResponseContract",
    "ManualReconciliationTransactionAllocationDraftResponseContract",
    "ManualReconciliationTransactionAllocationRequestContract",
    "UserCompanyAccessContract",
    "NotificationContract",
    "NotificationLogContract",
    "OcrConfirmParsedFieldsRequestContract",
    "OcrConfirmParsedFieldsResponseContract",
    "OcrParseInvoiceRequestContract",
    "OcrRuntimeContextContract",
    "OcrTaskAcceptedResponseContract",
    "OcrTaskSummaryResponseContract",
    "PostingPrepareRequestContract",
    "PostingPrepareResponseContract",
    "PostingRunRequestContract",
    "PostingRunResponseContract",
    "PreparedAccountingEventContract",
    "ReconciliationLinkContract",
    "ReportArtifactDetailResponseContract",
    "ReportArtifactExportMetadataResponseContract",
    "ReportArtifactListItemContract",
    "ReportArtifactListResponseContract",
    "ReportArtifactContract",
    "ReportExportFileContract",
    "ReportGenerateRequestContract",
    "ReportGenerateResponseContract",
    "ReportIssueContract",
    "SessionContract",
    "SessionIdentifierContract",
    "SettingsContract",
    "ShareScopeContract",
    "SourceFileContract",
    "StrictContractModel",
    "TraceReferenceContract",
    "TeamsConversationReferenceContract",
    "TeamsIdentityResolutionContract",
    "TeamsIdentityResolveRequestContract",
    "TeamsUserBindingContract",
    "TelemetryEventContract",
    "TransactionContract",
    "UserContract",
    "WorkItemContract",
]
