import type { AppRole } from "@keeya/contracts";

import { requestJson } from "@/lib/api-client";

export type TeamBindingDiagnosisCode =
  | "active_missing_tid_oid"
  | "manual_review_required"
  | "missing_binding"
  | "orphan_binding"
  | "pending_binding"
  | "stable"
  | "temporary_email_match"
  | "unknown_binding_status";

export type TeamBindingDiagnosisLevel = "critical" | "healthy" | "warning";

export type TeamBindingConversationReferenceSummary = {
  bot_id: string | null;
  conversation_id: string | null;
  service_url: string | null;
};

export type TeamBindingLatestSyncRun = {
  error_message: string | null;
  failed_count: number;
  finished_at: string | null;
  imported_count: number;
  started_at: string | null;
  status: string;
  updated_count: number;
};

export type TeamBindingDiagnosticsIntegration = {
  client_id: string | null;
  connection_status: string;
  created_at: string | null;
  integration_block_reason: string | null;
  integration_ready: boolean;
  last_sync_error: string | null;
  last_synced_at: string | null;
  latest_sync_run: TeamBindingLatestSyncRun | null;
  secret_last_four: string | null;
  teams_tenant_id: string | null;
  updated_at: string | null;
};

export type TeamBindingDiagnosticsMember = {
  access_id: string;
  action_required: boolean;
  binding_created_at: string | null;
  binding_status_raw: string | null;
  binding_updated_at: string | null;
  company_id: string;
  conversation_reference_summary: TeamBindingConversationReferenceSummary | null;
  diagnosis_code: TeamBindingDiagnosisCode;
  diagnosis_level: TeamBindingDiagnosisLevel;
  email: string;
  has_conversation_reference: boolean;
  matched_by: string | null;
  name: string;
  role: AppRole;
  teams_conversation_id: string | null;
  teams_object_id: string | null;
  teams_tenant_id: string | null;
  teams_user_id: string | null;
  teams_user_name: string | null;
  user_id: string;
};

export type TeamBindingDiagnosticsOrphanBinding = {
  action_required: true;
  binding_created_at: string | null;
  binding_id: string;
  binding_status_raw: string | null;
  binding_updated_at: string | null;
  company_id: string;
  conversation_reference_summary: TeamBindingConversationReferenceSummary | null;
  diagnosis_code: "orphan_binding";
  diagnosis_level: "critical";
  email: string;
  has_conversation_reference: boolean;
  matched_by: string | null;
  name: string;
  teams_conversation_id: string | null;
  teams_object_id: string | null;
  teams_tenant_id: string | null;
  teams_user_id: string | null;
  teams_user_name: string | null;
  user_id: string;
};

export type TeamBindingDiagnosticsSummary = {
  attention_members: number;
  healthy_members: number;
  manual_review_required: number;
  missing_bindings: number;
  orphan_bindings: number;
  pending_bindings: number;
  stable_bindings: number;
  temporary_email_matches: number;
  total_members: number;
};

export type TeamBindingDiagnosticsSnapshot = {
  integration: TeamBindingDiagnosticsIntegration;
  members: TeamBindingDiagnosticsMember[];
  orphan_bindings: TeamBindingDiagnosticsOrphanBinding[];
  summary: TeamBindingDiagnosticsSummary;
};

export async function fetchTeamBindingDiagnostics() {
  // 中文注释：诊断页必须走独立接口，直接消费原始绑定状态与诊断映射，
  // 不能复用成员快照的 Bound/Pending 折叠结果，否则会把高风险身份语义再次压平。
  return requestJson<TeamBindingDiagnosticsSnapshot>("/settings/team/binding-diagnostics");
}
