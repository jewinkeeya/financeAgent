import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("bank account settings api", () => {
  it("uses dedicated bank-account endpoints and management helper", () => {
    const source = readProjectFile("src/lib/bank-account-settings-api.ts");

    expect(source).toContain("fetchBankAccountSettings");
    expect(source).toContain("createBankAccount");
    expect(source).toContain("updateBankAccount");
    expect(source).toContain('"/settings/bank-accounts"');
    expect(source).toContain("canManageBankAccounts");
    expect(source).not.toContain("fetchAccountingProfile");
  });
});
