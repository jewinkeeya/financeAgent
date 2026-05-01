import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("memory rules api", () => {
  it("exposes dedicated helpers for listing, reading, mutating, and lifecycle-updating memory rules", () => {
    expect(existsSync(`${projectRoot}src/lib/memory-rules-api.ts`)).toBe(true);

    const source = readProjectFile("src/lib/memory-rules-api.ts");

    expect(source).toContain("fetchMemoryRules");
    expect(source).toContain("fetchMemoryRuleDetail");
    expect(source).toContain("createMemoryRule");
    expect(source).toContain("updateMemoryRule");
    expect(source).toContain("archiveMemoryRule");
    expect(source).toContain("reactivateMemoryRule");
    expect(source).toContain('"/api/memory/rules"');
    expect(source).toContain("apply_to_future");
    expect(source).toContain("counterparty_name");
    expect(source).toContain("pcg_code");
  });
});
