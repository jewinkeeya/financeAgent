import { describe, expect, it } from "vitest";

import { buildCompanyProfileRows } from "../../src/lib/company-profile-display";

describe("company profile display", () => {
  it("builds localized rows from stable codes", () => {
    const englishRows = buildCompanyProfileRows(
      {
        company_name: "ALL",
        company_scale_code: "10_50",
        default_locale: "en-US",
        main_business_code: "software_services",
      },
      "en-US",
    );
    const frenchRows = buildCompanyProfileRows(
      {
        company_name: "ALL",
        company_scale_code: "10_50",
        default_locale: "fr-FR",
        main_business_code: "software_services",
      },
      "fr-FR",
    );
    expect(englishRows.map((row) => row.label)).toEqual(["Company Name", "Main Business", "Company Size"]);
    expect(frenchRows.map((row) => row.label)).toEqual([
      "Nom de l'entreprise",
      "Activité principale",
      "Taille de l'entreprise",
    ]);
    expect(englishRows[1].value).toBe(
      "Information transmission, software and IT services / Software and IT services / Software development",
    );
    expect(englishRows[2].value).toBe("10-50");
  });
});
