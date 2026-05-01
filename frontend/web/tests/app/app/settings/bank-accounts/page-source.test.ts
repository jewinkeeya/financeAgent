import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("bank account settings page source contract", () => {
  it("uses the dedicated bank-account settings API and routes back to company/accounting profile", () => {
    const source = readProjectFile("src/app/app/settings/bank-accounts/page.tsx");

    expect(source).toContain("fetchBankAccountSettings");
    expect(source).toContain("createBankAccount");
    expect(source).toContain("updateBankAccount");
    expect(source).toContain("createEmptyBankAccountDraft");
    expect(source).toContain("/app/settings/company");
    expect(source).toContain("/app/settings/accounting-profile");
    expect(source).not.toContain("fetchAccountingProfile");
  });
});
