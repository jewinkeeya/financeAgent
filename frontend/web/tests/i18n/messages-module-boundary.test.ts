import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));
const messagesRoot = `${projectRoot}src/i18n/messages`;

function lineCount(path: string) {
  return readFileSync(path, "utf8").split("\n").length;
}

function listTypescriptFiles(root: string): string[] {
  return readdirSync(root).flatMap((entry) => {
    const path = join(root, entry);
    return statSync(path).isDirectory()
      ? listTypescriptFiles(path)
      : path.endsWith(".ts")
        ? [path]
        : [];
  });
}

describe("message catalog module boundaries", () => {
  it("keeps locale entry files as small composers over per-domain message modules", () => {
    const enModuleFiles = listTypescriptFiles(`${messagesRoot}/en`);
    const frModuleFiles = listTypescriptFiles(`${messagesRoot}/fr`);

    expect(enModuleFiles.length).toBeGreaterThanOrEqual(8);
    expect(frModuleFiles.length).toBeGreaterThanOrEqual(8);
    expect(lineCount(`${messagesRoot}/en.ts`)).toBeLessThanOrEqual(80);
    expect(lineCount(`${messagesRoot}/fr.ts`)).toBeLessThanOrEqual(80);
    expect(lineCount(`${projectRoot}src/i18n/messages-types.ts`)).toBeLessThan(1500);
    expect(lineCount(`${projectRoot}src/i18n/messages-types/artifacts.ts`)).toBeLessThanOrEqual(520);

    for (const file of [...enModuleFiles, ...frModuleFiles]) {
      expect(lineCount(file)).toBeLessThanOrEqual(600);
    }
  });
});
