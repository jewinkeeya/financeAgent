import type { AppRole } from "@keeya/contracts";

import { requestJson } from "@/lib/api-client";

export type { CompanyScaleCode, LocaleCode } from "./company-profile-types";
export type { CompanyProfileRow } from "./company-profile-types";
export type { CompanySettingsProfile } from "./company-profile-types";

import { type CompanyScaleCode, type CompanySettingsProfile, type LocaleCode } from "./company-profile-types";

export type BindingStatus = "Bound" | "Pending";
export const TEAM_MEMBER_ROLES = ["owner", "finance", "employee", "department_head"] as const satisfies readonly AppRole[];
export type TeamMemberRole = (typeof TEAM_MEMBER_ROLES)[number];

export type CompanyProfileSnapshot = CompanySettingsProfile;

export type CompanyProfileUpdateRequest = {
  company_name: string;
  company_scale_code: CompanyScaleCode;
  default_locale: LocaleCode;
  main_business_code: string;
};

export type TeamMember = {
  action_label: string;
  binding_status: BindingStatus;
  email: string;
  id: string;
  name: string;
  role: TeamMemberRole;
};

export type TeamSummary = {
  bound: number;
  pending: number;
  total: number;
};

export type TeamSettingsSnapshot = {
  connection_status: string;
  description: string;
  integration_block_reason: string | null;
  integration_ready: boolean;
  last_synced_at: string | null;
  members: TeamMember[];
  source_label: string;
  summary: TeamSummary;
  sync_label: string;
  title: string;
};

export type TeamMemberUpdateRequest = {
  role?: TeamMemberRole | null;
};

export type TeamMemberCreateRequest = {
  email: string;
  name: string;
  role: TeamMemberRole;
};

export type TeamIntegrationUpdateRequest = {
  client_id: string;
  client_secret: string;
  teams_tenant_id: string;
};

export const bindingStatusOptions: Array<{ label: string; value: BindingStatus }> = [
  { label: "Bound", value: "Bound" },
  { label: "Pending", value: "Pending" },
];

export async function fetchCompanyProfile() {
  return requestJson<CompanyProfileSnapshot>("/company/profile");
}

export async function updateCompanyProfile(payload: CompanyProfileUpdateRequest) {
  return requestJson<CompanyProfileSnapshot>("/company/profile", {
    body: payload,
    method: "PATCH",
  });
}

export async function fetchTeamSettings() {
  return requestJson<TeamSettingsSnapshot>("/settings/team");
}

export async function resyncTeamMembers() {
  return requestJson<TeamSettingsSnapshot>("/settings/team/resync", {
    method: "POST",
  });
}

export async function updateTeamMember(memberId: string, payload: TeamMemberUpdateRequest) {
  return requestJson<TeamSettingsSnapshot>(`/settings/team/members/${encodeURIComponent(memberId)}`, {
    body: payload,
    method: "PATCH",
  });
}

export async function createTeamMember(payload: TeamMemberCreateRequest) {
  return requestJson<TeamSettingsSnapshot>("/settings/team/members", {
    body: payload,
    method: "POST",
  });
}

export async function saveTeamIntegration(payload: TeamIntegrationUpdateRequest) {
  return requestJson<TeamSettingsSnapshot>("/settings/team/integration", {
    body: payload,
    method: "POST",
  });
}

export function createCompanyProfileDraft(snapshot: CompanyProfileSnapshot): CompanyProfileUpdateRequest {
  return {
    company_name: snapshot.company_name,
    company_scale_code: snapshot.company_scale_code,
    default_locale: snapshot.default_locale,
    main_business_code: snapshot.main_business_code,
  };
}

export function createTeamMemberDraft(member: TeamMember): TeamMemberUpdateRequest {
  return {
    role: member.role,
  };
}

export function createManualTeamMemberDraft(): TeamMemberCreateRequest {
  // AI 编辑注释：手动成员默认只给最小 employee 角色。
  // 管理员必须显式选择更高角色，避免新增成员时默认获得财务或管理能力。
  return {
    email: "",
    name: "",
    role: "employee",
  };
}

export function buildCompanyProfileRequest(
  snapshot: CompanyProfileSnapshot,
  patch: Partial<CompanyProfileUpdateRequest>,
): CompanyProfileUpdateRequest {
  return {
    company_name: patch.company_name ?? snapshot.company_name,
    company_scale_code: patch.company_scale_code ?? snapshot.company_scale_code,
    default_locale: patch.default_locale ?? snapshot.default_locale,
    main_business_code: patch.main_business_code ?? snapshot.main_business_code,
  };
}

export function buildTeamMemberRequest(
  member: TeamMember,
  patch: Partial<TeamMemberUpdateRequest>,
): TeamMemberUpdateRequest {
  return {
    role: patch.role ?? member.role,
  };
}
