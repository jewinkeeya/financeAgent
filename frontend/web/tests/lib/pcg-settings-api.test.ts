import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("pcg settings api", () => {
  it("exposes dedicated helpers for listing, creating, and updating PCG categories", () => {
    expect(existsSync(`${projectRoot}src/lib/pcg-settings-api.ts`)).toBe(true);

    const source = readProjectFile("src/lib/pcg-settings-api.ts");

    expect(source).toContain("fetchPcgSettingsCatalog");
    expect(source).toContain("createPcgCategory");
    expect(source).toContain("updatePcgCategory");
    expect(source).toContain('"/settings/pcg-categories"');
    expect(source).toContain("industry_scope");
    expect(source).toContain("allow_manual_classification");
  });
});
