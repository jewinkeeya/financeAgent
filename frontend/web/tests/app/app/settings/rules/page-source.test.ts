import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("rules management page source contract", () => {
  it("uses the dedicated memory rules helpers inside the shared settings shell", () => {
    const source = readProjectFile("src/app/app/settings/rules/page.tsx");

    expect(source).toContain("SettingsPageShell");
    expect(source).toContain("SettingsStatusPanel");
    expect(source).toContain("MemoryRulesDrawer");
    expect(source).toContain("fetchMemoryRules");
    expect(source).toContain("fetchMemoryRuleDetail");
    expect(source).toContain("createMemoryRule");
    expect(source).toContain("updateMemoryRule");
    expect(source).toContain("/app/settings/company");
    expect(source).not.toContain("window.location.reload()");
  });
});
