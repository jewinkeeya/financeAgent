import type { AuthSessionContext, EnterpriseType } from "@keeya/contracts";

import { requestJson } from "@/lib/api-client";

export type BankAccountSettingsWarning = {
  code: string;
  message: string;
};

export type BankAccountSettingsItem = {
  country_code: string;
  created_at?: string | null;
  display_name: string;
  enterprise_type: EnterpriseType | null;
  id: string;
  updated_at: string | null;
};

export type BankAccountRoutingSummary = {
  account_count: number;
  report_regime: string;
  template_route_enterprise_type: EnterpriseType | null;
  template_route_expected_report_regime: string | null;
  warnings: BankAccountSettingsWarning[];
};

export type BankAccountSettingsSnapshot = {
  accounts: BankAccountSettingsItem[];
  routing_summary: BankAccountRoutingSummary;
};

export type BankAccountSettingsRequest = {
  country_code: string;
  display_name: string;
  enterprise_type: EnterpriseType | null;
};

export async function fetchBankAccountSettings() {
  // 中文注释：银行账户页只能读取专用 bank_accounts 设置接口，
  // 不能借 accounting-profile 的只读诊断快照反推并回写 enterprise_type 真相源。
  return requestJson<BankAccountSettingsSnapshot>("/settings/bank-accounts");
}

export async function createBankAccount(payload: BankAccountSettingsRequest) {
  return requestJson<BankAccountSettingsSnapshot>("/settings/bank-accounts", {
    body: JSON.stringify(payload),
    method: "POST",
  });
}

export async function updateBankAccount(
  bankAccountId: string,
  payload: BankAccountSettingsRequest,
) {
  return requestJson<BankAccountSettingsSnapshot>(`/settings/bank-accounts/${bankAccountId}`, {
    body: JSON.stringify(payload),
    method: "PATCH",
  });
}

export function canManageBankAccounts(authContext: AuthSessionContext | null) {
  return Boolean(authContext?.permissions.allowed_actions.includes("team.manage"));
}
