import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("posting flow detail page source contract", () => {
  it("shows read-only lifecycle sections without rendering debit or credit journal lines", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/posting-flow/[ticketId]/page.tsx");

    // AI 编辑注释：详情页承接 Transactions detail 的对象页结构，但 Posting Flow
    // 只展示审批、认列、分摊、清账、正式分录和报表准备摘要；借贷分录行不属于本页范围。
    expect(pageSource).toContain("fetchPostingFlowDetail");
    expect(pageSource).toContain("formatPostingFlowApprovalStatus");
    expect(pageSource).toContain("formatPostingFlowStageStatus");
    expect(pageSource).toContain("formatPostingFlowTimelineEventLabel");
    expect(pageSource).toContain("formatPostingFlowTimelineEventDescription");
    expect(pageSource).toContain("approval");
    expect(pageSource).toContain("recognition");
    expect(pageSource).toContain("allocation");
    expect(pageSource).toContain("openItem");
    expect(pageSource).toContain("journal");
    expect(pageSource).toContain("reportReadiness");
    expect(pageSource).not.toContain("journal_lines");
    expect(pageSource).not.toContain("debit");
    expect(pageSource).not.toContain("credit");
  });
});
