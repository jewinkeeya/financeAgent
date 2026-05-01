import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("team binding diagnostics api", () => {
  it("uses a dedicated diagnostics endpoint instead of the folded team settings snapshot", () => {
    const source = readProjectFile("src/lib/team-binding-diagnostics-api.ts");

    expect(source).toContain("fetchTeamBindingDiagnostics");
    expect(source).toContain('"/settings/team/binding-diagnostics"');
    expect(source).not.toContain("TeamSettingsSnapshot");
  });
});
