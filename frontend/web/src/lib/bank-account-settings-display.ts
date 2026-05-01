import type { EnterpriseType } from "@keeya/contracts";

type Translate = (key: string, values?: Record<string, number | string>) => string;

export function formatEnterpriseTypeLabel(
  t: Translate,
  enterpriseType: EnterpriseType | null,
) {
  return t(`bankAccountsPage.enterpriseTypeOptions.${enterpriseType ?? "unknown"}`);
}

export function formatReportRegimeLabel(
  t: Translate,
  reportRegime: string | null,
) {
  if (!reportRegime) {
    return t("bankAccountsPage.none");
  }

  const reportRegimeKey = `bankAccountsPage.reportRegimeValues.${reportRegime}`;
  const translatedLabel = t(reportRegimeKey);
  return translatedLabel === reportRegimeKey ? reportRegime : translatedLabel;
}

export function resolveBankAccountWarningMessage(
  t: Translate,
  warningCode: string,
  fallback: string,
) {
  const warningKey = `bankAccountsPage.warningMessages.${warningCode}`;
  const translatedMessage = t(warningKey);
  return translatedMessage === warningKey ? fallback : translatedMessage;
}
