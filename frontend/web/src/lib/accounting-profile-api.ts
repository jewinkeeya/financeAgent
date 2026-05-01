import type { AuthSessionContext } from "@keeya/contracts";

import { requestJson } from "@/lib/api-client";

import {
  normalizeAccountingProfileIndustryType,
  type AccountingProfileIndustryType,
} from "./accounting-profile-display";

export type AccountingProfileSnapshot = {
  accounting_standard: string;
  chart_version: string;
  company_id: string;
  country_code: string;
  created_at: string | null;
  fiscal_year_start: string;
  functional_currency: string;
  industry_type_canonical: AccountingProfileIndustryType | string;
  industry_type_is_legacy: boolean;
  industry_type_raw: string;
  is_active: boolean;
  notes: string | null;
  profile_exists: boolean;
  report_regime: "base" | "abrege";
  template_route_enterprise_type: string | null;
  template_route_expected_report_regime: "base" | "abrege" | null;
  updated_at: string | null;
  warnings: Array<{
    code: string;
    message: string;
  }>;
};

export type AccountingProfileDraft = {
  accounting_standard: string;
  chart_version: string;
  country_code: string;
  fiscal_year_start: string;
  functional_currency: string;
  industry_type: string;
  is_active: boolean;
  notes: string;
  report_regime: "base" | "abrege";
};

export type AccountingProfileUpdateRequest = {
  accounting_standard: string;
  chart_version: string;
  country_code: string;
  fiscal_year_start: string;
  functional_currency: string;
  industry_type: string;
  is_active: boolean;
  notes: string | null;
  report_regime: "base" | "abrege";
};

export async function fetchAccountingProfile() {
  // 中文注释：这个资源是独立的 settings API，不再复用 company/profile，
  // 这样会计画像的读写契约就能和公司基础信息分离，避免前端继续把两类真相源混在一起。
  return requestJson<AccountingProfileSnapshot>("/settings/accounting-profile");
}

export async function updateAccountingProfile(payload: AccountingProfileUpdateRequest) {
  return requestJson<AccountingProfileSnapshot>("/settings/accounting-profile", {
    body: payload,
    method: "PATCH",
  });
}

export function createAccountingProfileDraft(snapshot: AccountingProfileSnapshot): AccountingProfileDraft {
  return {
    accounting_standard: snapshot.accounting_standard,
    chart_version: snapshot.chart_version,
    country_code: snapshot.country_code,
    fiscal_year_start: snapshot.fiscal_year_start,
    functional_currency: snapshot.functional_currency,
    industry_type: normalizeAccountingProfileIndustryType(
      String(snapshot.industry_type_canonical ?? snapshot.industry_type_raw),
    ),
    is_active: snapshot.is_active,
    notes: snapshot.notes ?? "",
    report_regime: snapshot.report_regime,
  };
}

export function buildAccountingProfileRequest(draft: AccountingProfileDraft): AccountingProfileUpdateRequest {
  return {
    accounting_standard: draft.accounting_standard.trim(),
    chart_version: draft.chart_version.trim(),
    country_code: draft.country_code.trim(),
    fiscal_year_start: draft.fiscal_year_start.trim(),
    functional_currency: draft.functional_currency.trim(),
    industry_type: normalizeAccountingProfileIndustryType(draft.industry_type),
    is_active: draft.is_active,
    notes: draft.notes.trim() ? draft.notes.trim() : null,
    report_regime: draft.report_regime,
  };
}

export function canEditAccountingProfile(authContext: AuthSessionContext | null) {
  // 中文注释：会计画像已经和规则库一样回到正式 action 口径。
  // 财务侧通过 `memory.rule_write` 进入，管理员通过 `team.manage` 兜底，
  // 前端不再依赖历史 permission package 字段推断能力。
  const allowedActions = new Set(authContext?.permissions.allowed_actions ?? []);
  return allowedActions.has("memory.rule_write") || allowedActions.has("team.manage");
}
