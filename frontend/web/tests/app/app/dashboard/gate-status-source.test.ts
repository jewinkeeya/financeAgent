import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("dashboard gate status source", () => {
  it("keeps release gate details out of the finance homepage", () => {
    const pageSource = readProjectFile("src/app/app/dashboard/page.tsx");

    // Dashboard 现在只展示传统财务首页摘要。
    // 发布门禁仍保留独立 adapter 测试，但不再强制塞回首页首屏。
    expect(pageSource).not.toContain("fetchDashboardGateStatus");
    expect(pageSource).not.toContain("getBlockingGateModules");
    expect(pageSource).not.toContain("gate.blockingTitle");
    expect(pageSource).not.toContain("workspace-demo-data.gate");
  });
});
