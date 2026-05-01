import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("posting flow page source contract", () => {
  it("renders the backend posting-flow read model instead of deriving status from rows", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/posting-flow/page.tsx");

    // AI 编辑注释：列表页以已审批通过审批单为主对象，只展示后端给出的 summary、
    // 状态摘要和 readiness，不在页面层从 transactions、allocations 或 journal rows 推导财务状态。
    expect(pageSource).toContain("fetchPostingFlowList");
    expect(pageSource).toContain("snapshot?.summary");
    expect(pageSource).toContain("buildPostingFlowChartSegments");
    expect(pageSource).toContain("formatPostingFlowTicketType");
    expect(pageSource).toContain("formatPostingFlowStageSummary(summary, fallback, t)");
    expect(pageSource).toContain("<svg");
    expect(pageSource).toContain("/app/artifacts/posting-flow/");
    expect(pageSource).not.toContain("fetchTransactions");
    expect(pageSource).not.toContain("fetchReconciliationWorkbench");
    expect(pageSource).not.toContain("journal_lines");
    expect(pageSource).not.toContain("reduce((summary");
  });
});
