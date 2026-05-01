import { describe, expect, it } from "vitest";

import {
  formatEnterpriseTypeLabel,
  formatReportRegimeLabel,
  resolveBankAccountWarningMessage,
} from "@/lib/bank-account-settings-display";

const messageCatalog: Record<string, string> = {
  "bankAccountsPage.enterpriseTypeOptions.petite": "Petite enterprise",
  "bankAccountsPage.enterpriseTypeOptions.unknown": "Not configured",
  "bankAccountsPage.none": "None",
  "bankAccountsPage.reportRegimeValues.abrege": "Abrege",
  "bankAccountsPage.warningMessages.missing_enterprise_type": "Enterprise type is still missing.",
};

function translate(key: string) {
  return messageCatalog[key] ?? key;
}

describe("bank account settings display helpers", () => {
  it("formats enterprise type labels with an unknown fallback", () => {
    expect(formatEnterpriseTypeLabel(translate, "petite")).toBe("Petite enterprise");
    expect(formatEnterpriseTypeLabel(translate, null)).toBe("Not configured");
  });

  it("formats report regime labels and keeps null or unknown values safe", () => {
    expect(formatReportRegimeLabel(translate, "abrege")).toBe("Abrege");
    expect(formatReportRegimeLabel(translate, null)).toBe("None");
    expect(formatReportRegimeLabel(translate, "custom")).toBe("custom");
  });

  it("uses translated warning copy when available and falls back to server detail otherwise", () => {
    expect(resolveBankAccountWarningMessage(translate, "missing_enterprise_type", "fallback")).toBe(
      "Enterprise type is still missing.",
    );
    expect(resolveBankAccountWarningMessage(translate, "unknown_code", "fallback")).toBe("fallback");
  });
});
