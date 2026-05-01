import type { EnterpriseType } from "@keeya/contracts";

import type { BankAccountSettingsItem, BankAccountSettingsRequest } from "./bank-account-settings-api";

export type BankAccountDraft = {
  country_code: string;
  display_name: string;
  enterprise_type: EnterpriseType | "";
};

export function createEmptyBankAccountDraft(): BankAccountDraft {
  return {
    country_code: "FR",
    display_name: "",
    enterprise_type: "",
  };
}

export function createBankAccountDraft(
  account: Pick<BankAccountSettingsItem, "country_code" | "display_name" | "enterprise_type">,
): BankAccountDraft {
  return {
    country_code: account.country_code.trim().toUpperCase(),
    display_name: account.display_name,
    enterprise_type: account.enterprise_type ?? "",
  };
}

export function buildBankAccountRequest(
  draft: BankAccountDraft,
): BankAccountSettingsRequest {
  return {
    country_code: draft.country_code.trim().toUpperCase(),
    display_name: draft.display_name.trim(),
    enterprise_type: draft.enterprise_type || null,
  };
}

export function isBankAccountDraftSubmittable(draft: BankAccountDraft) {
  return Boolean(draft.display_name.trim() && draft.country_code.trim());
}
