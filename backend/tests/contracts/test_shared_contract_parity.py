from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, get_args, get_type_hints

from keeya_contracts.auth import (
    ActivationCompleteRequestContract,
    ActivationCompleteResponseContract,
    InvitationIssueRequestContract,
    InvitationIssueResponseContract,
    InvitationResolveRequestContract,
    InvitationResolveResponseContract,
    LoginChallengeIssueRequestContract,
    LoginChallengeIssueResponseContract,
    LoginChallengeVerifyRequestContract,
    LoginChallengeVerifyResponseContract,
    LogoutResponseContract,
    SessionIssueResponseContract,
)
from keeya_contracts.shared import (
    ApprovalActionLogContract,
    ApprovalDraftIntakeRequestContract,
    ApprovalListScope,
    ApprovalPostingLinkResponseContract,
    ApprovalRuleHitContract,
    ApprovalSubmitCustomerCollectionRequestContract,
    ApprovalSubmitExpenseRequestContract,
    ApprovalSupplementRequestContract,
    ApprovalTicketContract,
    AuditLogContract,
    AuthContext,
    CollectionRevenueBridgeLinkContract,
    CollectionRevenueBridgeTraceabilityContract,
    CollectionRevenueLinkUpsertRequestContract,
    JobContract,
    JobItemContract,
    JournalEntryResponseContract,
    ManualClassificationUpsertRequestContract,
    ManualReconciliationAllocationLineContract,
    NotificationContract,
    OcrConfirmParsedFieldsRequestContract,
    OcrConfirmParsedFieldsResponseContract,
    OcrEmployeeResolutionPayloadContract,
    OcrEmployeeTeamActionRequestContract,
    OcrParseInvoiceRequestContract,
    OcrRuntimeContextContract,
    OcrTaskAcceptedResponseContract,
    OcrTaskSummaryResponseContract,
    ReportArtifactContract,
    ReportArtifactDetailResponseContract,
    ReportArtifactExportMetadataResponseContract,
    ReportArtifactListItemContract,
    ReportArtifactListResponseContract,
    ReportExportFileContract,
    ReportGenerateRequestContract,
    ReportGenerateResponseContract,
    ReportIssueContract,
    SessionIdentifierContract,
    SettingsContract,
    ShareScopeContract,
    SourceFileContract,
    TeamsConversationReferenceContract,
    TeamsIdentityResolutionContract,
    TeamsIdentityResolveRequestContract,
    TelemetryEventContract,
    TraceReferenceContract,
    UserCompanyAccessContract,
    WorkItemContract,
)
from keeya_domain import (
    ACCOUNTING_STANDARDS,
    ACTOR_TYPES,
    ALLOWED_ACTIONS,
    APP_ROLES,
    BUSINESS_STATE_ORDER,
    CHANNELS,
    DESKTOP_SURFACES,
    INDUSTRY_TYPES,
    REQUIRED_ACTION_TYPES,
    RESERVED_ACTIONS,
    RESERVED_JOB_TYPES,
    SHELL_STATE_ORDER,
    SOURCE_CHANNELS,
    TASK_STATE_ORDER,
    TEAM_BOT_MODES,
    VERIFICATION_STATUS_ORDER,
    ActorType,
    AppRole,
    BusinessState,
    Channel,
    DataScope,
    DesktopSurface,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
    RequiredActionType,
    ShellState,
    SourceChannel,
    TaskState,
    TeamBotMode,
    VerificationStatus,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
TS_CONTRACTS_PATH = BACKEND_ROOT.parent / "frontend/contracts/src/index.ts"


def _extract_ts_array(name: str) -> tuple[str, ...]:
    contents = TS_CONTRACTS_PATH.read_text(encoding="utf-8")
    pattern = re.compile(rf"export const {name} = \[(.*?)\] as const;", re.DOTALL)
    match = pattern.search(contents)
    assert match is not None, f"missing TypeScript constant {name}"
    return tuple(re.findall(r'"([^\"]+)"', match.group(1)))


def _assert_ts_type_export(name: str) -> None:
    contents = TS_CONTRACTS_PATH.read_text(encoding="utf-8")
    assert f"export type {name} =" in contents, f"missing TypeScript type export {name}"


def test_domain_and_typescript_enum_values_stay_in_sync() -> None:
    """
    测试说明：
    测试场景标识：
    test_domain_and_typescript_enum_values_stay_in_sync
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    expected = {
        "SHELL_STATES": SHELL_STATE_ORDER,
        "TASK_STATES": TASK_STATE_ORDER,
        "BUSINESS_STATES": BUSINESS_STATE_ORDER,
        "REQUIRED_ACTION_TYPES": REQUIRED_ACTION_TYPES,
        "VERIFICATION_STATUSES": VERIFICATION_STATUS_ORDER,
        "CHANNELS": CHANNELS,
        "SOURCE_CHANNELS": SOURCE_CHANNELS,
        "DESKTOP_SURFACES": DESKTOP_SURFACES,
        "TEAM_BOT_MODES": TEAM_BOT_MODES,
        "ACTOR_TYPES": ACTOR_TYPES,
        "APP_ROLES": APP_ROLES,
        "ALLOWED_ACTIONS": ALLOWED_ACTIONS,
        "INDUSTRY_TYPES": INDUSTRY_TYPES,
        "ACCOUNTING_STANDARDS": ACCOUNTING_STANDARDS,
        "RESERVED_ACTIONS": RESERVED_ACTIONS,
        "RESERVED_JOB_TYPES": RESERVED_JOB_TYPES,
    }

    for name, values in expected.items():
        assert _extract_ts_array(name) == values


def test_python_shared_contracts_reference_frozen_domain_types() -> None:
    """
    测试说明：
    测试场景标识：
    test_python_shared_contracts_reference_frozen_domain_types
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    auth_hints = get_type_hints(AuthContext)
    session_identifier_hints = get_type_hints(SessionIdentifierContract)
    share_scope_hints = get_type_hints(ShareScopeContract)
    settings_hints = get_type_hints(SettingsContract)
    source_file_hints = get_type_hints(SourceFileContract)
    job_hints = get_type_hints(JobContract)
    job_item_hints = get_type_hints(JobItemContract)
    work_item_hints = get_type_hints(WorkItemContract)
    notification_hints = get_type_hints(NotificationContract)
    audit_log_hints = get_type_hints(AuditLogContract)
    approval_ticket_hints = get_type_hints(ApprovalTicketContract)
    approval_draft_intake_hints = get_type_hints(ApprovalDraftIntakeRequestContract)
    approval_submit_expense_hints = get_type_hints(ApprovalSubmitExpenseRequestContract)
    approval_submit_collection_hints = get_type_hints(
        ApprovalSubmitCustomerCollectionRequestContract
    )
    approval_supplement_hints = get_type_hints(ApprovalSupplementRequestContract)
    approval_posting_link_hints = get_type_hints(ApprovalPostingLinkResponseContract)
    approval_action_log_hints = get_type_hints(ApprovalActionLogContract)
    approval_rule_hit_hints = get_type_hints(ApprovalRuleHitContract)
    collection_revenue_link_request_hints = get_type_hints(
        CollectionRevenueLinkUpsertRequestContract
    )
    collection_revenue_bridge_link_hints = get_type_hints(CollectionRevenueBridgeLinkContract)
    collection_revenue_bridge_traceability_hints = get_type_hints(
        CollectionRevenueBridgeTraceabilityContract
    )
    journal_entry_response_hints = get_type_hints(JournalEntryResponseContract)
    manual_classification_request_hints = get_type_hints(ManualClassificationUpsertRequestContract)
    manual_reconciliation_line_hints = get_type_hints(
        ManualReconciliationAllocationLineContract
    )
    access_hints = get_type_hints(UserCompanyAccessContract)
    ocr_confirm_request_hints = get_type_hints(OcrConfirmParsedFieldsRequestContract)
    ocr_confirm_response_hints = get_type_hints(OcrConfirmParsedFieldsResponseContract)
    ocr_employee_action_hints = get_type_hints(OcrEmployeeTeamActionRequestContract)
    ocr_employee_resolution_hints = get_type_hints(OcrEmployeeResolutionPayloadContract)
    ocr_request_hints = get_type_hints(OcrParseInvoiceRequestContract)
    ocr_runtime_hints = get_type_hints(OcrRuntimeContextContract)
    ocr_response_hints = get_type_hints(OcrTaskAcceptedResponseContract)
    ocr_summary_hints = get_type_hints(OcrTaskSummaryResponseContract)
    telemetry_event_hints = get_type_hints(TelemetryEventContract)
    teams_conversation_hints = get_type_hints(TeamsConversationReferenceContract)
    teams_resolution_hints = get_type_hints(TeamsIdentityResolutionContract)
    teams_resolve_request_hints = get_type_hints(TeamsIdentityResolveRequestContract)
    manual_classification_request_hints = get_type_hints(ManualClassificationUpsertRequestContract)

    assert auth_hints["actor_type"] is ActorType
    assert auth_hints["role"] is AppRole
    assert auth_hints["data_scope"] is DataScope
    assert auth_hints["channel"] is Channel
    assert auth_hints["llm_view_scope"] is LlmViewScope
    assert auth_hints["masking_policy"] is MaskingPolicy
    assert auth_hints["request_source"] is RequestSource
    assert auth_hints["session_id"] is SessionIdentifierContract
    # 中文注释：本次权限模型收敛后，`AuthContext` 和 `UserCompanyAccessContract`
    # 都不能再暴露 `permission_packages`；运行时权限真相统一来自 role policy
    # 与上下文约束，避免 contract 层继续保留已经废弃的中间抽象。
    assert "permission_packages" not in auth_hints
    assert "permission_packages" not in access_hints
    assert access_hints["role"] is AppRole
    assert auth_hints["share_scope"] == ShareScopeContract | None

    assert session_identifier_hints["channel"] is Channel
    assert share_scope_hints["permissions"] == list[str]
    assert share_scope_hints["resource_ids"] == list[str]

    assert "accounting_standard" not in settings_hints
    assert "industry_type" not in settings_hints
    assert source_file_hints["source_channel"] is SourceChannel
    assert set(get_args(ApprovalListScope)) == {
        "all",
        "action_required",
        "submitted_by_me",
        "reviewed_by_me",
        "draft",
    }
    assert source_file_hints["original_filename"] == str | None
    assert job_hints["task_state"] is TaskState
    assert job_hints["verification_status"] is VerificationStatus
    assert job_item_hints["task_state"] is TaskState
    assert job_item_hints["blocked_action_type"] == RequiredActionType | None
    assert work_item_hints["shell_state"] is ShellState
    assert work_item_hints["business_state"] is BusinessState
    assert work_item_hints["required_action_type"] == RequiredActionType | None
    assert notification_hints["channel"] is Channel
    assert notification_hints["task_state"] is TaskState
    assert audit_log_hints["request_source"] is RequestSource
    assert approval_ticket_hints["source_channel"] is SourceChannel
    assert approval_draft_intake_hints["approval_request_instance_id"] == str | None
    assert "duplicate_ticket_ids" not in approval_draft_intake_hints
    assert "duplicate_ticket_ids" not in approval_submit_expense_hints
    assert approval_submit_collection_hints["receivable_ref"] == str | None
    assert approval_submit_collection_hints["collection_bank_ref"] == str | None
    assert approval_submit_collection_hints["matched_invoice_ids"] == list[str] | None
    assert approval_supplement_hints["evidence_source_file_ids"] == list[str] | None
    assert approval_posting_link_hints["payment_export_batch_no"] == str | None
    assert (
        approval_posting_link_hints["collection_revenue_bridge"]
        == CollectionRevenueBridgeTraceabilityContract | None
    )
    assert approval_action_log_hints["comment"] == str | None
    assert approval_rule_hit_hints["snapshot_json"] == dict[str, object]
    assert collection_revenue_link_request_hints["company_id"] is str
    assert collection_revenue_link_request_hints["collection_ticket_id"] is str
    assert collection_revenue_link_request_hints["revenue_ticket_id"] is str
    assert collection_revenue_link_request_hints["link_type"] is str
    assert collection_revenue_link_request_hints["notes"] == str | None
    assert collection_revenue_bridge_link_hints["link_id"] is str
    assert collection_revenue_bridge_link_hints["collection_ticket_id"] is str
    assert collection_revenue_bridge_link_hints["revenue_ticket_id"] is str
    assert collection_revenue_bridge_link_hints["link_type"] is str
    assert collection_revenue_bridge_traceability_hints["applicable"] is bool
    assert get_args(collection_revenue_bridge_traceability_hints["ticket_role"]) == (
        "collection",
        "revenue",
    )
    assert get_args(collection_revenue_bridge_traceability_hints["status"]) == (
        "linked",
        "missing",
    )
    assert collection_revenue_bridge_traceability_hints["warning_codes"] == list[str]
    assert collection_revenue_bridge_traceability_hints["links"] == list[
        CollectionRevenueBridgeLinkContract
    ]
    assert journal_entry_response_hints["reversal_of_entry_id"] == str | None
    assert manual_classification_request_hints["apply_to_future"] is bool
    assert manual_reconciliation_line_hints["apply_pcg_to_future"] is bool
    assert ocr_confirm_request_hints["actor_id"] is str
    assert ocr_confirm_request_hints["role"] is str
    assert ocr_confirm_request_hints["channel"] is Channel
    assert ocr_confirm_request_hints["confirmed_fields"] == dict[
        str, str | int | float | bool | None
    ]
    assert ocr_confirm_request_hints["override_reason"] == str | None
    assert ocr_confirm_response_hints["task_state"] is TaskState
    assert ocr_confirm_response_hints["verification_status"] is VerificationStatus
    assert ocr_employee_action_hints["job_item_id"] is str
    assert ocr_employee_action_hints["object_version"] is str
    assert ocr_employee_action_hints["action_type"] is RequiredActionType
    assert ocr_employee_action_hints["channel"] is Channel
    assert ocr_employee_action_hints["company_id"] is str
    assert get_args(ocr_employee_action_hints["employee_decision"]) == (
        "correct",
        "incorrect",
    )
    assert get_args(ocr_employee_action_hints["resume_target"]) == (
        "finance_confirm_fields",
        "replacement_ocr_job",
    )
    assert ocr_employee_resolution_hints["schema"] == Literal["ocr_employee_resolution_v1"]
    assert ocr_employee_resolution_hints["replacement_source_file_id"] == str | None
    assert ocr_employee_resolution_hints["new_job_id"] == str | None
    assert ocr_request_hints["source_channel"] is SourceChannel
    assert ocr_request_hints["channel"] is Channel
    assert ocr_runtime_hints["source_channel"] is SourceChannel
    assert ocr_runtime_hints["channel"] is Channel
    assert ocr_runtime_hints["desktop_surface"] == DesktopSurface | None
    assert ocr_runtime_hints["team_bot_mode"] == TeamBotMode | None
    assert ocr_runtime_hints["task_state"] is TaskState
    assert ocr_runtime_hints["verification_status"] is VerificationStatus
    assert ocr_runtime_hints["requires_user_action_type"] == RequiredActionType | None
    assert ocr_response_hints["task_state"] is TaskState
    assert ocr_response_hints["verification_status"] is VerificationStatus
    assert ocr_summary_hints["current_job_item_id"] == str | None
    assert ocr_summary_hints["object_version"] == str | None
    assert ocr_summary_hints["required_actor_role"] == str | None
    assert ocr_summary_hints["employee_resolution_payload"] == (
        OcrEmployeeResolutionPayloadContract | None
    )
    assert telemetry_event_hints["event_id"] is str
    assert telemetry_event_hints["occurred_at"] is str
    assert telemetry_event_hints["channel"] is Channel
    assert telemetry_event_hints["job_id"] is str
    assert telemetry_event_hints["business_ref_type"] is str
    assert telemetry_event_hints["business_ref_id"] is str
    assert telemetry_event_hints["tool_name"] == str | None
    assert telemetry_event_hints["task_state"] is TaskState
    assert telemetry_event_hints["verification_status"] is VerificationStatus
    assert telemetry_event_hints["required_action_type"] == RequiredActionType | None
    assert telemetry_event_hints["reason_codes"] == list[str] | None
    assert telemetry_event_hints["failure_type"] == str | None
    assert teams_conversation_hints["service_url"] is str
    assert teams_resolution_hints["actor_type"] is ActorType
    assert manual_classification_request_hints["apply_to_future"] is bool
    assert (
        teams_resolution_hints["conversation_reference"]
        == TeamsConversationReferenceContract | None
    )
    assert (
        teams_resolve_request_hints["conversation_reference"]
        == TeamsConversationReferenceContract | None
    )


def test_auth_flow_contracts_are_exported_in_python_and_typescript() -> None:
    """
    测试说明：
    测试场景标识：
    test_auth_flow_contracts_are_exported_in_python_and_typescript
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    auth_flow_contracts = [
        InvitationIssueRequestContract,
        InvitationIssueResponseContract,
        InvitationResolveRequestContract,
        InvitationResolveResponseContract,
        SessionIssueResponseContract,
        ActivationCompleteRequestContract,
        ActivationCompleteResponseContract,
        LoginChallengeIssueRequestContract,
        LoginChallengeIssueResponseContract,
        LoginChallengeVerifyRequestContract,
        LoginChallengeVerifyResponseContract,
        LogoutResponseContract,
    ]

    for contract in auth_flow_contracts:
        assert contract.__name__.endswith("Contract")
        _assert_ts_type_export(contract.__name__)

    contents = TS_CONTRACTS_PATH.read_text(encoding="utf-8")
    assert "export type CompanyInvitationContract =" not in contents
    manual_classification_pattern = (
        r"export type ManualClassificationUpsertRequestContract = \{"
        r"\s+pcg_code: string;"
        r"\s+reasoning\?: string \| null;"
        r"\s+apply_to_future\?: boolean;"
    )
    assert re.search(manual_classification_pattern, contents, re.DOTALL)
    manual_reconciliation_line_pattern = (
        r"export type ManualReconciliationAllocationLineContract = \{"
        r".*allocated_pcg_code\?: string \| null;"
        r"\s+apply_pcg_to_future\?: boolean;"
    )
    assert re.search(manual_reconciliation_line_pattern, contents, re.DOTALL)


def test_approval_draft_intake_contract_supports_request_instance_without_duplicate_ids() -> None:
    """审批草稿 intake 允许实例幂等键，但不暴露历史重复审批 ID 给前端。"""
    _assert_ts_type_export("ApprovalDraftIntakeRequestContract")
    contents = TS_CONTRACTS_PATH.read_text(encoding="utf-8")
    draft_intake_pattern = (
        r"export type ApprovalDraftIntakeRequestContract = \{"
        r".*source_file_id: string;"
        r".*approval_request_instance_id\?: string \| null;"
        r".*approval_intent: \"expense\" \| \"external_service_purchase\";"
    )
    assert re.search(draft_intake_pattern, contents, re.DOTALL)
    assert "duplicate_ticket_ids" not in contents


def test_collection_revenue_bridge_contracts_are_exported_and_keep_values_in_sync() -> None:
    """
    测试说明：
    测试场景标识：
    test_collection_revenue_bridge_contracts_are_exported_and_keep_values_in_sync
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    _assert_ts_type_export("CollectionRevenueLinkUpsertRequestContract")
    _assert_ts_type_export("CollectionRevenueBridgeLinkContract")
    _assert_ts_type_export("CollectionRevenueBridgeTraceabilityContract")
    _assert_ts_type_export("ApprovalPostingLinkResponseContract")
    assert _extract_ts_array("COLLECTION_REVENUE_BRIDGE_TICKET_ROLES") == (
        "collection",
        "revenue",
    )
    assert _extract_ts_array("COLLECTION_REVENUE_BRIDGE_TRACEABILITY_STATUSES") == (
        "linked",
        "missing",
    )


def test_reporting_contracts_are_exported_and_keep_template_routing_internal() -> None:
    """报表请求契约不能把 enterprise_type/report_regime 暴露给调用方。

    否则调用方会反向劫持模板路由，破坏 `bank_accounts.enterprise_type`
    作为主真相源的边界。
    """

    reporting_contracts = [
        ReportIssueContract,
        TraceReferenceContract,
        ReportExportFileContract,
        ReportGenerateRequestContract,
        ReportGenerateResponseContract,
        ReportArtifactContract,
        ReportArtifactListItemContract,
        ReportArtifactListResponseContract,
        ReportArtifactDetailResponseContract,
        ReportArtifactExportMetadataResponseContract,
    ]

    for contract in reporting_contracts:
        _assert_ts_type_export(contract.__name__)

    request_hints = get_type_hints(ReportGenerateRequestContract)
    issue_hints = get_type_hints(ReportIssueContract)
    trace_ref_hints = get_type_hints(TraceReferenceContract)
    export_file_hints = get_type_hints(ReportExportFileContract)
    artifact_hints = get_type_hints(ReportArtifactContract)
    list_item_hints = get_type_hints(ReportArtifactListItemContract)
    list_response_hints = get_type_hints(ReportArtifactListResponseContract)
    detail_response_hints = get_type_hints(ReportArtifactDetailResponseContract)
    export_response_hints = get_type_hints(ReportArtifactExportMetadataResponseContract)

    assert "enterprise_type" not in request_hints
    assert "report_regime" not in request_hints
    assert request_hints["report_type"] is str
    assert request_hints["export_format"] is str
    assert request_hints["requested_template"] == str | None
    assert request_hints["report_family"] is str
    assert request_hints["strict_mode"] is bool

    assert issue_hints["code"] is str
    assert issue_hints["message"] is str
    assert issue_hints["severity"] is str
    assert trace_ref_hints["ref_type"] is str
    assert trace_ref_hints["ref_id"] is str
    assert export_file_hints["export_format"] is str
    assert export_file_hints["file_name"] is str

    assert artifact_hints["verification_status"] is VerificationStatus
    assert artifact_hints["requested_template"] == str | None
    assert artifact_hints["template_used"] is str
    assert artifact_hints["source_mode"] is str
    assert artifact_hints["warnings"] == list[ReportIssueContract]
    assert artifact_hints["errors"] == list[ReportIssueContract]
    assert artifact_hints["trace_refs"] == list[TraceReferenceContract]
    assert artifact_hints["exports"] == list[ReportExportFileContract]
    assert "report_regime" not in artifact_hints

    assert list_item_hints["artifact"] is ReportArtifactContract
    assert list_response_hints["items"] == list[ReportArtifactListItemContract]
    assert detail_response_hints["artifact"] is ReportArtifactContract
    assert export_response_hints["artifact_id"] is str
    assert export_response_hints["exports"] == list[ReportExportFileContract]


def test_ocr_employee_team_action_contracts_are_exported_to_typescript() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_employee_team_action_contracts_are_exported_to_typescript
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    for contract in (
        OcrEmployeeTeamActionRequestContract,
        OcrEmployeeResolutionPayloadContract,
        OcrTaskSummaryResponseContract,
    ):
        _assert_ts_type_export(contract.__name__)

    contents = TS_CONTRACTS_PATH.read_text(encoding="utf-8")
    assert "employee_decision: \"correct\" | \"incorrect\";" in contents
    assert "resume_target: \"finance_confirm_fields\" | \"replacement_ocr_job\";" in contents
    assert "employee_resolution_payload?: OcrEmployeeResolutionPayloadContract | null;" in contents
