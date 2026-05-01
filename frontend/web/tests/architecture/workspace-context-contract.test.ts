import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("workspace context contract", () => {
  it("does not keep a dedicated workspace context fetch layer for main chat wiring", () => {
    const layoutSource = readProjectFile("src/app/app/layout.tsx");
    const chatPageSource = readProjectFile("src/app/app/chat/page.tsx");
    const settingsPageSource = readProjectFile("src/app/app/settings/company/page.tsx");

    expect(existsSync(`${projectRoot}src/components/workspace/workspace-context.tsx`)).toBe(false);
    expect(layoutSource).not.toContain("WorkspaceContextProvider");
    expect(chatPageSource).not.toContain("useWorkspaceContext");
    expect(settingsPageSource).not.toContain("refreshWorkspaceContext");
  });
});
