import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("dashboard gate publish-ready rendering", () => {
  it("does not render release-gate drill-down details on the finance homepage", () => {
    const pageSource = readProjectFile("src/app/app/dashboard/page.tsx");

    // Dashboard 的待处理区只保留申请单审批、对账、报表生成三类业务待办；
    // gate status 的 blocking module drill-down 不属于这个首页职责。
    expect(pageSource).not.toContain("blocking_modules");
    expect(pageSource).not.toContain("details_url");
    expect(pageSource).not.toContain("gate.blockingModules");
  });
});
