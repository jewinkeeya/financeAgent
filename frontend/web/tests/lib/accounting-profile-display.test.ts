import { describe, expect, it } from "vitest";

import {
  buildAccountingProfileIndustryOptions,
  buildAccountingProfileRows,
  normalizeAccountingProfileIndustryType,
  resolveAccountingProfileIndustryType,
} from "../../src/lib/accounting-profile-display";

describe("accounting profile display", () => {
  it("normalizes legacy industry codes into the local canonical accounting profile set", () => {
    expect(normalizeAccountingProfileIndustryType("651")).toBe("service");
    expect(normalizeAccountingProfileIndustryType("524")).toBe("retail");
    expect(normalizeAccountingProfileIndustryType("unknown")).toBe("generic");

    const resolved = resolveAccountingProfileIndustryType("524", "fr-FR");
    expect(resolved.canonicalValue).toBe("retail");
    expect(resolved.isLegacy).toBe(true);
    expect(resolved.label).toBe("Commerce / détail");
  });

  it("builds localized rows and options without depending on shared INDUSTRY_TYPES", () => {
    const options = buildAccountingProfileIndustryOptions("en-US");
    const rows = buildAccountingProfileRows(
      {
        accounting_standard: "PCG_2026",
        chart_version: "2026.01",
        country_code: "FR",
        fiscal_year_start: "2025-01-01",
        functional_currency: "EUR",
        industry_type_canonical: "retail",
        industry_type_raw: "524",
        industry_type_is_legacy: true,
        is_active: true,
        notes: "legacy retail profile",
        report_regime: "abrege",
        template_route_enterprise_type: null,
      },
      "en-US",
    );

    expect(options.map((option) => option.value)).toEqual(["generic", "service", "restauration", "retail", "production"]);
    expect(rows.find((row) => row.label === "Industry type")?.value).toBe("Commerce / retail");
    expect(rows.find((row) => row.label === "Industry type")?.note).toContain("524");
    expect(rows.find((row) => row.label === "Template route enterprise type")?.value).toBe("Never");
  });
});
