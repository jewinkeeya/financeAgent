export const APP_NAME = "Keeya Finance";

export const WORKSPACE_SERVICES = ["api", "worker", "teams-bot"] as const;

export type WorkspaceService = (typeof WORKSPACE_SERVICES)[number];

export const SHELL_STATES = [
  "home",
  "inbox",
  "records",
  "reports",
  "approvals",
  "settings",
] as const;

export const TASK_STATES = [
  "pending",
  "queued",
  "running",
  "requires_user_action",
  "succeeded",
  "failed",
  "cancelled",
  "expired",
] as const;

export const BUSINESS_STATES = [
  "draft",
  "processing",
  "pending_user_action",
  "pending_supplemental",
  "pending_finance_review",
  "pending_owner_review",
  "completed",
  "rejected",
  "cancelled",
  "archived",
] as const;

export const REQUIRED_ACTION_TYPES = [
  "upload_materials",
  "upload_missing_file",
  "confirm_fields",
  "correct_classification",
  "approve_request",
  "return_for_supplement",
  "resolve_duplicate",
  "mark_invalid",
  "review_report_warning",
] as const;

export const VERIFICATION_STATUSES = ["pending", "PASS", "WARN", "FAIL"] as const;

export const CHANNELS = ["desktop", "team_bot", "share", "system"] as const;

export const SOURCE_CHANNELS = ["desktop", "team_bot", "share", "system"] as const;

export const DESKTOP_SURFACES = [
  "dashboard",
  "inbox",
  "ocr_review",
  "records",
  "approvals",
  "report_center",
  "settings",
] as const;

export const TEAM_BOT_MODES = [
  "chat_reply",
  "card_action",
  "upload_entry",
  "approval_notice",
] as const;

export const ACTOR_TYPES = ["user", "reviewer", "system"] as const;

export const APP_ROLES = [
  "owner",
  "finance",
  "employee",
  "department_head",
  "external_reviewer",
  "system",
] as const;

export const ALLOWED_ACTIONS = [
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
] as const;

export const RESERVED_ACTIONS = ["payment.execute"] as const;

export const RESERVED_JOB_TYPES = ["payment_execution"] as const;

export const INDUSTRY_TYPES = [
  "unknown",
  "restaurant",
  "software_services",
  "retail",
  "professional_services",
] as const;

export const ACCOUNTING_STANDARDS = ["PCG_2026"] as const;

export const REPORT_REGIMES = ["base", "abrege"] as const;

export const ENTERPRISE_TYPES = ["micro", "petite", "moyenne", "grande"] as const;

export const DATA_SCOPES = [
  "self_only",
  "company_all",
  "summary_only",
  "share_limited",
  "approval_context_only",
  "system_scope",
] as const;

export const LLM_VIEW_SCOPES = [
  "none",
  "summary_only",
  "authorized_detail",
  "approval_context",
  "share_limited",
] as const;

export const MASKING_POLICIES = ["none", "partial_mask", "strict_mask"] as const;

export const REQUEST_SOURCES = [
  "chat",
  "bot_card",
  "page_action",
  "webhook",
  "scheduler",
] as const;

export const PCG_BALANCE_DIRECTIONS = ["DEBIT", "CREDIT", "MIXED"] as const;

export const RULE_MATCH_FIELDS = [
  "counterparty",
  "description",
  "counterparty_or_description",
] as const;

export const RULE_MATCH_MODES = ["contains_any", "contains_all", "regex"] as const;

export const RULE_SOURCE_SCOPES = ["system", "ops", "user"] as const;

export const MATCH_STATUSES = [
  "unique_match",
  "multiple_candidates",
  "no_match",
  "manual_match",
  "partial_match",
] as const;

export const RECONCILIATION_STATUSES = [
  "Matched",
  "Partial_Match",
  "Missing_Approval",
  "Missing_Transaction",
  "Missing_Receipt",
] as const;

export const MATCH_CONFIDENCE_LEVELS = ["high", "medium", "low", "manual"] as const;

export const CLASSIFICATION_STATUSES = [
  "auto_classified",
  "user_corrected",
  "pending",
  "classification_failed",
] as const;

export const CLASSIFICATION_SOURCES = [
  "invoice_inference",
  "rule_memory",
  "preset_keyword",
  "industry_override",
  "llm",
  "manual_correction",
] as const;

export const ALLOCATION_DIRECTIONS = ["outbound", "inbound"] as const;

export const ALLOCATION_MATCH_MODES = [
  "auto_1_1",
  "auto_1_n",
  "auto_n_1",
  "manual",
] as const;

export const ALLOCATION_STATUSES = ["draft", "confirmed", "cancelled"] as const;

export const ACCOUNTING_EVENT_READINESS_STATUSES = [
  "ready_for_accounting_event",
  "pending_classification",
  "pending_reconciliation",
  "pending_allocation_confirmation",
  "blocked_manual_review",
] as const;

export type ShellState = (typeof SHELL_STATES)[number];
export type TaskState = (typeof TASK_STATES)[number];
export type BusinessState = (typeof BUSINESS_STATES)[number];
export type RequiredActionType = (typeof REQUIRED_ACTION_TYPES)[number];
export type VerificationStatus = (typeof VERIFICATION_STATUSES)[number];
export type Channel = (typeof CHANNELS)[number];
export type SourceChannel = (typeof SOURCE_CHANNELS)[number];
export type DesktopSurface = (typeof DESKTOP_SURFACES)[number];
export type TeamBotMode = (typeof TEAM_BOT_MODES)[number];
export type ActorType = (typeof ACTOR_TYPES)[number];
export type AppRole = (typeof APP_ROLES)[number];
export type AllowedAction = (typeof ALLOWED_ACTIONS)[number];
export type IndustryType = (typeof INDUSTRY_TYPES)[number];
export type AccountingStandard = (typeof ACCOUNTING_STANDARDS)[number];
export type ReportRegime = (typeof REPORT_REGIMES)[number];
export type EnterpriseType = (typeof ENTERPRISE_TYPES)[number];
export type DataScope = (typeof DATA_SCOPES)[number];
export type LlmViewScope = (typeof LLM_VIEW_SCOPES)[number];
export type MaskingPolicy = (typeof MASKING_POLICIES)[number];
export type RequestSource = (typeof REQUEST_SOURCES)[number];
export type PcgBalanceDirection = (typeof PCG_BALANCE_DIRECTIONS)[number];
export type RuleMatchField = (typeof RULE_MATCH_FIELDS)[number];
export type RuleMatchMode = (typeof RULE_MATCH_MODES)[number];
export type RuleSourceScope = (typeof RULE_SOURCE_SCOPES)[number];
export type MatchStatus = (typeof MATCH_STATUSES)[number];
export type ReconciliationStatus = (typeof RECONCILIATION_STATUSES)[number];
export type MatchConfidence = (typeof MATCH_CONFIDENCE_LEVELS)[number];
export type ClassificationStatus = (typeof CLASSIFICATION_STATUSES)[number];
export type ClassificationSource = (typeof CLASSIFICATION_SOURCES)[number];
export type AllocationDirection = (typeof ALLOCATION_DIRECTIONS)[number];
export type AllocationMatchMode = (typeof ALLOCATION_MATCH_MODES)[number];
export type AllocationStatus = (typeof ALLOCATION_STATUSES)[number];
export type AccountingEventReadinessStatus =
  (typeof ACCOUNTING_EVENT_READINESS_STATUSES)[number];

export type SessionIdentifier = {
  raw: string;
  namespace: string;
  channel: Channel;
  subject: string;
  opaque_id: string;
};

export type ShareScope = {
  share_link_id: string;
  scope_code: string;
  permissions: string[];
  resource_ids: string[];
  reviewer_email?: string | null;
  expires_at?: string | null;
};

export type TeamsConversationReference = {
  service_url: string;
  conversation_id: string;
  bot_id?: string | null;
};

export type AuthContext = {
  user_id?: string | null;
  actor_id: string;
  actor_type: ActorType;
  company_id: string;
  role: AppRole;
  data_scope: DataScope;
  allowed_actions: AllowedAction[];
  llm_view_scope: LlmViewScope;
  masking_policy: MaskingPolicy;
  channel: Channel;
  session_id: SessionIdentifier;
  request_source: RequestSource;
  share_scope?: ShareScope | null;
  is_current_node_actor?: boolean | null;
};

export type AuthSessionUser = {
  id?: string | null;
  name?: string | null;
  email?: string | null;
};

export type AuthSessionActor = {
  id: string;
  type: ActorType;
  role: AppRole;
  is_current_node_actor?: boolean | null;
};

export type AuthSessionCompany = {
  id: string;
  name?: string | null;
};

export type AuthSessionPermissions = {
  allowed_actions: AllowedAction[];
  data_scope: DataScope;
  llm_view_scope: LlmViewScope;
  masking_policy: MaskingPolicy;
};

export type AuthSession = {
  id: SessionIdentifier;
  channel: Channel;
  request_source: RequestSource;
  share_scope?: ShareScope | null;
};

export type AuthSessionContext = {
  user: AuthSessionUser;
  actor: AuthSessionActor;
  company: AuthSessionCompany;
  permissions: AuthSessionPermissions;
  session: AuthSession;
};

export type CompanyContract = {
  id: string;
  name: string;
  country_code: string;
};

export type UserContract = {
  id: string;
  email?: string | null;
};

export type UserCompanyAccessContract = {
  id: string;
  company_id: string;
  user_id: string;
  role: AppRole;
};

export type SessionContract = {
  id: string;
  company_id: string;
  actor_id: string;
  actor_type: ActorType;
  channel: Channel;
  share_scope?: ShareScope | null;
};

export type TeamsUserBindingContract = {
  id: string;
  company_id: string;
  user_id: string;
  teams_user_id: string;
  teams_tenant_id?: string | null;
  teams_object_id?: string | null;
  teams_conversation_id?: string | null;
  teams_user_name?: string | null;
  conversation_reference?: TeamsConversationReference | null;
  binding_status: string;
  matched_by: string;
};

export type TeamsIdentityResolveRequestContract = {
  company_id: string;
  teams_user_id: string;
  teams_tenant_id?: string | null;
  teams_object_id?: string | null;
  email?: string | null;
  teams_conversation_id?: string | null;
  teams_user_name?: string | null;
  conversation_reference?: TeamsConversationReference | null;
};

export type TeamsIdentityResolutionContract = {
  company_id: string;
  user_id?: string | null;
  actor_id: string;
  actor_type: ActorType;
  binding_status: string;
  matched_by: string;
  needs_manual_review: boolean;
  conversation_reference?: TeamsConversationReference | null;
};

export type InvitationIssueRequestContract = {
  target_email: string;
  delivery_mode: string;
};

export type InvitationIssueResponseContract = {
  // Issue 成功响应只给运营人工兜底所需的 code/link；
  // invitation_id、company_id 和 raw magic_link_token 仍属于后端内部边界。
  status: string;
  delivery_status: string;
  target_email: string;
  delivery_mode: string;
  invite_code: string;
  magic_link_url: string;
  expires_at: string;
};

export type InvitationResolveRequestContract = {
  invite_code?: string | null;
  magic_link_token?: string | null;
};

export type InvitationResolveResponseContract = {
  status: string;
  invitation_id: string;
  company_id?: string | null;
  target_email: string;
  company_name?: string | null;
  expires_at: string;
};

export type SessionIssueResponseContract = {
  status: string;
  session_id: string;
  expires_at: string;
  company_id: string;
  user_id: string;
  email: string;
};

export type ActivationCompleteRequestContract = {
  invite_code?: string | null;
  magic_link_token?: string | null;
  company_name: string;
  company_scale_code?: string | null;
  main_business_code?: string | null;
  default_locale?: string;
  company_scale?: string | null;
  company_type?: string | null;
  consent_agreed: boolean;
};

export type ActivationCompleteResponseContract = SessionIssueResponseContract;

export type LoginChallengeIssueRequestContract = {
  email: string;
  challenge_type: string;
};

export type LoginChallengeIssueResponseContract = {
  status: string;
  email: string;
  challenge_type: string;
  preview_code?: string | null;
  preview_magic_link_token?: string | null;
};

export type LoginChallengeVerifyRequestContract = {
  email: string;
  challenge_type: string;
  code?: string | null;
  magic_link_token?: string | null;
};

export type LoginChallengeVerifyResponseContract = SessionIssueResponseContract;

export type LogoutResponseContract = {
  status: string;
};

export type SettingsContract = {
  company_id: string;
  company_name?: string | null;
  main_business_code?: string | null;
  company_scale_code?: string | null;
  default_locale?: string;
  consent_agreed_at?: string | null;
  updated_at?: string | null;
};

export type SourceFileContract = {
  id: string;
  company_id: string;
  storage_key: string;
  original_filename?: string | null;
  mime_type: string;
  file_size: number;
  checksum: string;
  source_channel: SourceChannel;
  uploader_id?: string | null;
  preview_url?: string | null;
  download_url?: string | null;
};

export type OcrParseInvoiceRequestContract = {
  source_file_id: string;
  source_channel: SourceChannel;
  actor_id: string;
  role: string;
  channel: Channel;
  locale?: string | null;
  company_id?: string | null;
};

export type OcrConfirmParsedFieldsRequestContract = {
  source_file_id: string;
  job_id: string;
  job_version: number;
  message_version: number;
  action_token: string;
  action_expires_at: string;
  actor_id: string;
  role: string;
  channel: Channel;
  confirmed_fields: Record<string, string | number | boolean | null>;
  override_reason?: string | null;
  locale?: string | null;
  company_id?: string | null;
};

export type OcrEmployeeResolutionPayloadContract = {
  schema?: "ocr_employee_resolution_v1";
  decision: "correct" | "incorrect";
  feedback_note?: string | null;
  has_replacement?: boolean;
  replacement_source_file_id?: string | null;
  outcome: "finance_handoff" | "replacement_submitted";
  new_job_id?: string | null;
  resolved_at: string;
};

export type OcrEmployeeTeamActionRequestContract = {
  source_file_id: string;
  job_id: string;
  job_item_id: string;
  job_version: number;
  message_version: number;
  object_version: string;
  action_type: RequiredActionType;
  action_token: string;
  action_expires_at: string;
  actor_id: string;
  role: string;
  channel: Channel;
  company_id: string;
  employee_decision: "correct" | "incorrect";
  feedback_note?: string | null;
  replacement_source_file_id?: string | null;
  resume_target: "finance_confirm_fields" | "replacement_ocr_job";
  locale?: string | null;
};

export type OcrRuntimeContextContract = {
  actor_id: string;
  company_id: string;
  role: string;
  channel: Channel;
  source_channel: SourceChannel;
  locale: string;
  module_hint: string;
  desktop_surface?: DesktopSurface | null;
  team_bot_mode?: TeamBotMode | null;
  surface?: string | null;
  mode?: string | null;
  task_state: TaskState;
  verification_status: VerificationStatus;
  requires_user_action_type?: RequiredActionType | null;
  allowed_actions: string[];
};

export type PromptContextContract = {
  role: string;
  channel: Channel;
};

export type PromptManifestEntryContract = {
  prompt_id: string;
  prompt_version: string;
  module_hint: string;
  purpose: string;
  path: string;
  supported_role: string[];
  supported_channel: Channel[];
  supported_contexts: PromptContextContract[];
};

export type PromptManifestContract = {
  prompts: PromptManifestEntryContract[];
};

export type PromptRuntimeReferenceContract = {
  prompt_id: string;
  prompt_version: string;
  prompt_path: string;
  module_hint?: string | null;
  role?: string | null;
  channel?: Channel | null;
};

export type OcrTaskAcceptedResponseContract = {
  accepted: boolean;
  status: string;
  job_id: string;
  job_type: string;
  task_state: TaskState;
  verification_status: VerificationStatus;
  required_action_type?: RequiredActionType | null;
  business_ref_type: string;
  business_ref_id: string;
  job_version?: number;
  message_version?: number;
  action_token?: string | null;
  action_expires_at?: string | null;
  message: string;
  context_summary: OcrRuntimeContextContract;
};

export type OcrConfirmParsedFieldsResponseContract = {
  accepted: boolean;
  status: string;
  job_id: string;
  job_type: string;
  task_state: TaskState;
  verification_status: VerificationStatus;
  required_action_type?: RequiredActionType | null;
  business_ref_type: string;
  business_ref_id: string;
  job_version?: number;
  message_version?: number;
  action_token?: string | null;
  action_expires_at?: string | null;
  message: string;
  context_summary: OcrRuntimeContextContract;
};

export type OcrTaskSummaryResponseContract = {
  job_id: string;
  job_type: string;
  task_state: TaskState;
  verification_status: VerificationStatus;
  required_action_type?: RequiredActionType | null;
  business_ref_type: string;
  business_ref_id: string;
  job_version?: number;
  message_version?: number;
  action_token?: string | null;
  action_expires_at?: string | null;
  current_job_item_id?: string | null;
  object_version?: string | null;
  required_actor_role?: string | null;
  is_expired?: boolean;
  is_superseded?: boolean;
  is_stale?: boolean;
  stale_reason?: string | null;
  expired_reason?: string | null;
  superseded_by_job_id?: string | null;
  employee_resolution_payload?: OcrEmployeeResolutionPayloadContract | null;
};

export type TelemetryEventContract = {
  event_id: string;
  event_type: string;
  occurred_at: string;
  company_ref: string;
  role: string;
  channel: Channel;
  module: string;
  job_id: string;
  business_ref_type: string;
  business_ref_id: string;
  tool_name?: string | null;
  task_state: TaskState;
  verification_status: VerificationStatus;
  required_action_type?: RequiredActionType | null;
  prompt_id?: string | null;
  prompt_version?: string | null;
  prompt_path?: string | null;
  module_hint?: string | null;
  prompt_status?: string | null;
  latency_ms?: number | null;
  model_version?: string | null;
  token_in?: number | null;
  token_out?: number | null;
  reason_code?: string | null;
  error_code?: string | null;
  reason_codes?: string[] | null;
  failure_type?: string | null;
};

export type BankAccountContract = {
  id: string;
  company_id: string;
  display_name: string;
  enterprise_type?: EnterpriseType | null;
  country_code: string;
};

export type JobContract = {
  id: string;
  company_id: string;
  job_type: string;
  initiator_id: string;
  task_state: TaskState;
  verification_status: VerificationStatus;
  source_channel: SourceChannel;
  business_ref_type: string;
  business_ref_id: string;
  required_actor_role?: string | null;
  required_actor_ref?: string | null;
  job_version: number;
  dedupe_key?: string | null;
  latest_message?: string | null;
  deadline_at?: string | null;
  expire_at?: string | null;
  attempt_count: number;
  max_attempts: number;
  retryable: boolean;
  cancel_requested: boolean;
  cancel_requested_by?: string | null;
  superseded_by_job_id?: string | null;
  timeout_reason?: string | null;
  failure_reason?: string | null;
  expired_reason?: string | null;
  current_job_item_id?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
};

export type JobItemContract = {
  id: string;
  job_id: string;
  item_key: string;
  seq_no: number;
  task_state: TaskState;
  job_version: number;
  attempt_count: number;
  max_attempts: number;
  retryable: boolean;
  blocked_action_type?: RequiredActionType | null;
  action_token?: string | null;
  action_expires_at?: string | null;
  resume_target?: string | null;
  lease_owner?: string | null;
  lease_expires_at?: string | null;
  heartbeat_at?: string | null;
  last_error?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
};

export type WorkItemContract = {
  id: string;
  company_id: string;
  job_id?: string | null;
  object_type: string;
  object_id: string;
  shell_state: ShellState;
  business_state: BusinessState;
  required_action_type?: RequiredActionType | null;
  assignee_user_id?: string | null;
  assignee_role?: string | null;
  summary?: string | null;
  deeplink_url?: string | null;
  deadline_at?: string | null;
  closed_at?: string | null;
};

export type NotificationContract = {
  id: string;
  company_id: string;
  job_id: string;
  recipient_id: string;
  channel: Channel;
  event_type: string;
  job_type: string;
  task_state: TaskState;
  object_type: string;
  object_id: string;
  message_version: number;
  summary: string;
  required_actor_role?: string | null;
  next_action?: string | null;
  deeplink_url?: string | null;
  deadline_at?: string | null;
  dedupe_key: string;
};

export type NotificationLogContract = {
  id: string;
  notification_id: string;
  delivery_status: string;
  dedupe_key: string;
  delivery_attempt: number;
  delivered_at?: string | null;
  error_code?: string | null;
};

export type AuditLogContract = {
  id: string;
  company_id: string;
  actor_id: string;
  actor_role?: string | null;
  action: string;
  object_type: string;
  object_id: string;
  request_source: RequestSource;
  job_id?: string | null;
  reason?: string | null;
};

export type InvoiceContract = {
  id: string;
  company_id: string;
  source_file_id: string;
  verification_status: VerificationStatus;
  confirmation_status: string;
  supplier_name?: string | null;
  invoice_number?: string | null;
  invoice_date?: string | null;
  invoice_amount_minor?: number | null;
  currency: string;
  suggested_category_id?: string | null;
  suggested_pcg_code?: string | null;
  line_items_json?: Record<string, unknown>[] | null;
  ocr_confidence?: number | null;
  invoice_status: string;
};

export type TransactionContract = {
  id: string;
  company_id: string;
  bank_account_id: string;
  source_file_id?: string | null;
  booked_at: string;
  amount_minor: number;
  currency: string;
  counterparty_name?: string | null;
  description?: string | null;
  bank_reference?: string | null;
  reconciliation_status: string;
  original_currency?: string | null;
  original_amount_minor?: number | null;
};

export type ClassificationContract = {
  id: string;
  company_id: string;
  transaction_id: string;
  invoice_id?: string | null;
  pcg_code?: string | null;
  pcg_name_fr?: string | null;
  pcg_name_en?: string | null;
  classification_status: ClassificationStatus;
  reconciliation_status?: ReconciliationStatus | null;
  confidence?: number | null;
  source?: ClassificationSource | null;
  reasoning?: string | null;
  matched_rule_id?: string | null;
  industry_type?: string | null;
  created_by: string;
  version_no: number;
  status: string;
};

export type ReconciliationLinkContract = {
  id: string;
  company_id: string;
  transaction_id: string;
  invoice_id?: string | null;
  approval_ticket_id?: string | null;
  status: string;
};

export type ApprovalTicketContract = {
  id: string;
  company_id: string;
  ticket_type: string;
  source_doc_id: string;
  status: string;
  current_node?: string | null;
  applicant_id?: string | null;
  amount_minor: number;
  currency: string;
  source_channel: SourceChannel;
  counterparty_name?: string | null;
  expected_date?: string | null;
  due_date?: string | null;
  external_reference?: string | null;
  evidence_source_file_ids?: string[] | null;
  matched_transaction_id?: string | null;
  reconciliation_status?: string | null;
  match_score?: number | null;
  match_source?: string | null;
  manual_payment_ref?: string | null;
  ticket_version: number;
};

export type ApprovalListScope = "all" | "action_required" | "submitted_by_me" | "reviewed_by_me" | "draft";

export type ApprovalTicketListItemContract = {
  ticket: ApprovalTicketContract;
  title?: string | null;
  applicant_label?: string | null;
  purpose?: string | null;
  requires_action: boolean;
  submitted_by_me: boolean;
  reviewed_by_me: boolean;
  terminal_decision?: "approved" | "rejected" | null;
  evidence_count: number;
  rule_hit_count: number;
  latest_action_at?: string | null;
  created_at: string;
  updated_at: string;
  detail_href: string;
};

export type ApprovalTicketListResponseContract = {
  scope: ApprovalListScope;
  items: ApprovalTicketListItemContract[];
  count: number;
  total: number;
  page: number;
  page_size: number;
};

export type ApprovalDraftIntakeRequestContract = {
  source_file_id: string;
  source_file_ids?: string[] | null;
  approval_request_instance_id?: string | null;
  approval_intent: "expense" | "external_service_purchase";
  purpose_description?: string | null;
  locale?: string | null;
};

export type ApprovalActionLogContract = {
  id: string;
  company_id: string;
  ticket_id: string;
  node_code: string;
  approver_id?: string | null;
  action: string;
  comment?: string | null;
  acted_at: string;
};

export type ApprovalRuleHitContract = {
  id: string;
  company_id: string;
  ticket_id: string;
  rule_code: string;
  hit_result: string;
  reason?: string | null;
  snapshot_json: Record<string, unknown>;
};

export type ApprovalApproveRequestContract = {
  comment?: string | null;
  ticket_version?: number | null;
};

export type ApprovalRejectRequestContract = {
  comment?: string | null;
  ticket_version?: number | null;
};

export type ApprovalReturnRequestContract = {
  comment?: string | null;
  missing_fields?: string[] | null;
  return_target_node?: "applicant_supplement" | "department_review" | null;
  ticket_version?: number | null;
};

export type ApprovalSupplementRequestContract = {
  supplement_items: string[];
  evidence_source_file_ids?: string[] | null;
  purpose_description?: string | null;
  amount_minor?: number | null;
  ticket_version?: number | null;
};

export type ApprovalCloseRequestContract = {
  comment?: string | null;
};

export type ApprovalStateTransitionContract = {
  from_status?: string | null;
  to_status: string;
  from_node?: string | null;
  to_node?: string | null;
};

export type ApprovalNotificationPlanContract = {
  notification_id: string;
  ticket_id: string;
  event_type: string;
  channel: string;
  receiver: string;
  status: string;
  retry_count: number;
  sent_at: string;
  summary: string;
  ticket_type?: string | null;
  amount_minor?: number | null;
  currency?: string | null;
  current_status?: string | null;
  handler_id?: string | null;
  handled_at?: string | null;
  next_action?: string | null;
  locale?: string | null;
};

export type ApprovalWorkflowResponseContract = {
  message: string;
  result_status: string;
  ticket: ApprovalTicketContract;
  state_transition?: ApprovalStateTransitionContract | null;
  action_log?: ApprovalActionLogContract | null;
  rule_hits: ApprovalRuleHitContract[];
  notifications: ApprovalNotificationPlanContract[];
};

export type ApprovalTicketDetailResponseContract = {
  ticket: ApprovalTicketContract;
  action_logs: ApprovalActionLogContract[];
  rule_hits: ApprovalRuleHitContract[];
  workflow_context?: Record<string, unknown> | null;
};

// 这组 reporting contracts 只冻结“报表正式产物”的共享边界：
// 1. 请求侧不暴露 enterprise_type/report_regime，避免调用方篡改模板路由真相源；
// 2. artifact 只表达已生成快照与导出元数据，不回流成底层计算真相；
// 3. warning/error/trace/export 先统一成轻量结构，后续 runtime 可以继续 additive 扩展。
export type ReportIssueContract = {
  code: string;
  message: string;
  severity: string;
  field?: string | null;
};

export type TraceReferenceContract = {
  ref_type: string;
  ref_id: string;
  label?: string | null;
};

export type ReportExportFileContract = {
  export_id: string;
  export_format: string;
  file_name: string;
  mime_type: string;
  storage_key?: string | null;
  download_url?: string | null;
  checksum?: string | null;
  size_bytes?: number | null;
  generated_at?: string | null;
};

export type ReportArtifactContract = {
  id: string;
  company_id: string;
  report_type: string;
  period_key: string;
  period_from: string;
  period_to: string;
  requested_template?: string | null;
  template_used: string;
  report_family: string;
  strict_mode: boolean;
  source_mode: string;
  source_version: string;
  trace_version: number;
  version_no: number;
  verification_status: VerificationStatus;
  snapshot_json: Record<string, unknown>;
  warnings: ReportIssueContract[];
  errors: ReportIssueContract[];
  disclaimer?: string | null;
  trace_refs: TraceReferenceContract[];
  exports: ReportExportFileContract[];
  is_finalized: boolean;
  generated_at?: string | null;
};

export type ReportGenerateRequestContract = {
  report_type: string;
  export_format?: string;
  requested_template?: string | null;
  report_family: string;
  strict_mode: boolean;
  period_from?: string | null;
  period_to?: string | null;
  compare_previous?: boolean;
  finalize?: boolean;
};

export type ReportGenerateResponseContract = {
  status: string;
  artifacts: ReportArtifactContract[];
  warnings: ReportIssueContract[];
  errors: ReportIssueContract[];
  disclaimer?: string | null;
};

export type ReportArtifactListItemContract = {
  artifact: ReportArtifactContract;
  title?: string | null;
  subtitle?: string | null;
};

export type ReportArtifactListResponseContract = {
  items: ReportArtifactListItemContract[];
  total: number;
};

export type ReportArtifactDetailResponseContract = {
  artifact: ReportArtifactContract;
};

export type ReportArtifactExportMetadataResponseContract = {
  artifact_id: string;
  exports: ReportExportFileContract[];
};

export type AnalysisQueryLogContract = {
  id: string;
  company_id: string;
  actor_id: string;
  question_hash: string;
  request_source: RequestSource;
  guardrail_status: string;
};

export type PcgCategoryContract = {
  pcg_code: string;
  pcg_class: number;
  accounting_standard: AccountingStandard;
  chart_version: string;
  label_fr: string;
  label_en?: string | null;
  label_zh?: string | null;
  display_name_sme: string;
  display_name_fr: string;
  display_name_en?: string | null;
  display_name_zh?: string | null;
  balance_direction?: PcgBalanceDirection | null;
  needs_invoice: boolean;
  industry_scope: string[];
  report_bucket?: string | null;
  allow_manual_classification: boolean;
  legal_ref?: string | null;
  icon?: string | null;
  color?: string | null;
  is_active: boolean;
};

export type PcgCategoryListItemContract = {
  pcg_code: string;
  display_name: string;
  label: string;
  icon?: string | null;
  color?: string | null;
  balance_direction?: PcgBalanceDirection | null;
  needs_invoice: boolean;
  report_bucket?: string | null;
  allow_manual_classification: boolean;
};

export type PcgCategoryListResponseContract = {
  items: PcgCategoryListItemContract[];
  total: number;
};

export type CompanyAccountingProfileContract = {
  company_id: string;
  country_code: string;
  accounting_standard: AccountingStandard;
  chart_version: string;
  report_regime: ReportRegime;
  industry_type: string;
  functional_currency: string;
  fiscal_year_start: string;
  notes?: string | null;
  is_active: boolean;
};

export type PresetKeywordRuleContract = {
  rule_id: string;
  rule_name: string;
  keywords: string[];
  match_field: RuleMatchField;
  match_mode: RuleMatchMode;
  default_pcg_code: string;
  confidence: number;
  priority: number;
  source_scope: RuleSourceScope;
  notes?: string | null;
  is_active: boolean;
};

export type PresetKeywordRuleOverrideContract = {
  id: string;
  rule_id: string;
  industry_type: string;
  override_pcg_code: string;
  confidence_override?: number | null;
  priority_override?: number | null;
  override_reason?: string | null;
};

export type InvoiceTransactionMatchContract = {
  id: string;
  company_id: string;
  approval_ticket_id?: string | null;
  invoice_id?: string | null;
  transaction_id?: string | null;
  batch_id?: string | null;
  match_status: string;
  reconciliation_status: ReconciliationStatus;
  score?: number | null;
  match_confidence?: string | null;
  match_source?: string | null;
  candidate_rank?: number | null;
  collision_group_key?: string | null;
  notes?: string | null;
};

export type ReconciliationAllocationContract = {
  id: string;
  allocation_group_id: string;
  company_id: string;
  source_object_type: string;
  source_object_id: string;
  source_line_id?: string | null;
  approval_ticket_id?: string | null;
  invoice_id?: string | null;
  source_file_id?: string | null;
  bank_transaction_id: string;
  allocated_amount_minor: number;
  currency: string;
  allocation_direction: AllocationDirection;
  allocated_pcg_code?: string | null;
  allocation_basis?: string | null;
  match_mode: AllocationMatchMode;
  match_evidence_json?: Record<string, unknown> | null;
  confidence?: number | null;
  confirmed_by?: string | null;
  confirmed_at?: string | null;
  status: AllocationStatus;
};

export type ManualReconciliationAllocationLineContract = {
  approval_ticket_id: string;
  source_line_id?: string | null;
  invoice_id?: string | null;
  source_file_id?: string | null;
  bank_transaction_id: string;
  allocated_amount_minor: number;
  currency: string;
  allocation_direction: AllocationDirection;
  allocated_pcg_code?: string | null;
  apply_pcg_to_future?: boolean;
};

export type ManualReconciliationVoucherLineContract = {
  source_line_id: string;
  invoice_id?: string | null;
  source_file_id?: string | null;
  label?: string | null;
  amount_minor: number;
  currency: string;
  suggested_pcg_code?: string | null;
};

export type ManualReconciliationAllocationCandidateContract = {
  approval_ticket_id: string;
  ticket_type: string;
  title?: string | null;
  counterparty_name?: string | null;
  amount_minor: number;
  currency: string;
  expected_date?: string | null;
  due_date?: string | null;
  reconciliation_status?: string | null;
  detail_href: string;
  voucher_lines: ManualReconciliationVoucherLineContract[];
};

export type ManualReconciliationTransactionAllocationRequestContract = {
  reasoning?: string | null;
  lines: ManualReconciliationAllocationLineContract[];
};

export type ManualReconciliationAllocationRequestContract = {
  company_id: string;
  allocation_group_id: string;
  reasoning?: string | null;
  lines: ManualReconciliationAllocationLineContract[];
};

export type ManualReconciliationAllocationResponseContract = {
  company_id: string;
  allocation_group_id: string;
  status: AllocationStatus;
  reconciliation_status: ReconciliationStatus;
  items: ReconciliationAllocationContract[];
};

export type ManualReconciliationTransactionAllocationDraftResponseContract = {
  company_id: string;
  transaction_id: string;
  allocation_group_id: string;
  existing_lines: ReconciliationAllocationContract[];
  candidates: ManualReconciliationAllocationCandidateContract[];
};

export type TransactionListItemContract = {
  id: string;
  booked_at: string;
  amount_minor: number;
  currency: string;
  counterparty_name?: string | null;
  description?: string | null;
  bank_reference?: string | null;
  reconciliation_status: string;
  classification_status?: ClassificationStatus | null;
  pcg_code?: string | null;
  source?: ClassificationSource | null;
  confidence?: number | null;
  approval_ticket_id?: string | null;
  match_status?: string | null;
  match_score?: number | null;
  match_confidence?: string | null;
  match_source?: string | null;
  allocation_group_id?: string | null;
  allocation_status?: AllocationStatus | null;
  allocation_confidence?: number | null;
  candidate_count?: number | null;
};

export type TransactionListResponseContract = {
  items: TransactionListItemContract[];
  total: number;
};

export type ManualClassificationUpsertRequestContract = {
  pcg_code: string;
  reasoning?: string | null;
  apply_to_future?: boolean;
};

export type ManualClassificationUpsertResponseContract = {
  transaction_id: string;
  pcg_code: string;
  classification_status: ClassificationStatus;
  source: ClassificationSource;
  confidence: number;
  version_no: number;
  refreshed_report_artifact_ids: string[];
};

export type MatchInvoiceRequestContract = {
  company_id: string;
  approval_ticket_id?: string | null;
  transaction_id?: string | null;
  batch_mode: boolean;
};

export type MatchInvoiceItemContract = {
  approval_ticket_id?: string | null;
  invoice_id?: string | null;
  transaction_id?: string | null;
  match_status: string;
  reconciliation_status: ReconciliationStatus;
  score?: number | null;
  allocation_status?: AllocationStatus | null;
};

export type MatchInvoiceResponseContract = {
  company_id: string;
  batch_id: string;
  matched_count: number;
  unmatched_count: number;
  items: MatchInvoiceItemContract[];
};

export type RunClassificationRequestContract = {
  company_id: string;
  period_from: string;
  period_to: string;
};

export type ClassificationRunItemContract = {
  transaction_id: string;
  pcg_code?: string | null;
  classification_status: ClassificationStatus;
  source?: ClassificationSource | null;
  confidence?: number | null;
  accounting_event_readiness_status: AccountingEventReadinessStatus;
  reason_codes: string[];
};

export type ClassificationRunResponseContract = {
  company_id: string;
  classified_count: number;
  failed_count: number;
  ready_for_accounting_event_count: number;
  items: ClassificationRunItemContract[];
};

export type DashboardSummaryContract = {
  company_id: string;
  pending_classification_count: number;
  low_confidence_count: number;
  pending_reconciliation_count: number;
  ready_for_accounting_event_count: number;
};

export const COLLECTION_REVENUE_BRIDGE_TICKET_ROLES = [
  "collection",
  "revenue",
] as const;

export type CollectionRevenueBridgeTicketRole =
  (typeof COLLECTION_REVENUE_BRIDGE_TICKET_ROLES)[number];

export const COLLECTION_REVENUE_BRIDGE_TRACEABILITY_STATUSES = [
  "linked",
  "missing",
] as const;

export type CollectionRevenueBridgeTraceabilityStatus =
  (typeof COLLECTION_REVENUE_BRIDGE_TRACEABILITY_STATUSES)[number];

export type CollectionRevenueLinkUpsertRequestContract = {
  company_id: string;
  collection_ticket_id: string;
  revenue_ticket_id: string;
  link_type?: string;
  notes?: string | null;
};

export type CollectionRevenueBridgeLinkContract = {
  link_id: string;
  collection_ticket_id: string;
  revenue_ticket_id: string;
  link_type: string;
  linked_by?: string | null;
  linked_at?: string | null;
  notes?: string | null;
};

export type CollectionRevenueBridgeTraceabilityContract = {
  applicable: boolean;
  ticket_role: CollectionRevenueBridgeTicketRole;
  status: CollectionRevenueBridgeTraceabilityStatus;
  warning_codes: string[];
  links: CollectionRevenueBridgeLinkContract[];
};

export type ApprovalPostingLinkResponseContract = {
  link_id: string;
  company_id: string;
  ticket_id: string;
  ticket_type: string;
  allocation_group_id?: string | null;
  payment_execution_ref?: string | null;
  payment_export_batch_no?: string | null;
  approval_display_ref?: string | null;
  bank_reference_json?: Record<string, unknown> | null;
  posting_status: string;
  posting_refs: Record<string, unknown>;
  last_posted_at?: string | null;
  collection_revenue_bridge?: CollectionRevenueBridgeTraceabilityContract | null;
};
