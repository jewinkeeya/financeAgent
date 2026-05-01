import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

describe("settings secret input", () => {
  it("keeps the client secret masked by default and renders a reveal action", () => {
    const source = readFileSync(`${projectRoot}src/components/workspace/settings-secret-input.tsx`, "utf8");

    expect(source).toContain('type: visible ? "text" : "password"');
    expect(source).toContain("revealDurationMs = 3000");
    expect(source).toContain('"aria-label": visible ? copy.teamIntegration.hideSecret : copy.teamIntegration.showSecret');
    expect(source).toContain('name: visible ? "hideSecret" : "showSecret"');
    expect(source).toContain('cn("pr-12", className)');
  });
});
