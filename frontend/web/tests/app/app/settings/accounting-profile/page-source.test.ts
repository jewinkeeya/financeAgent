import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("accounting profile page source contract", () => {
  it("uses a dedicated accounting profile API and local helper instead of shared industry types", () => {
    const source = readProjectFile("src/app/app/settings/accounting-profile/page.tsx");

    expect(source).toContain("fetchAccountingProfile");
    expect(source).toContain("updateAccountingProfile");
    expect(source).toContain("buildAccountingProfileIndustryOptions");
    expect(source).toContain("canEditAccountingProfile");
    expect(source).toContain("/app/settings/company");
    expect(source).not.toContain("INDUSTRY_TYPES");
  });

  it("links template-routing fixes to the dedicated bank-account settings page", () => {
    const source = readProjectFile("src/app/app/settings/accounting-profile/page.tsx");

    expect(source).toContain("/app/settings/bank-accounts");
  });
});
