import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("reconciliation page source contract", () => {
  it("renders approval-transaction match records instead of a transactions clone", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/reconciliation/page.tsx");

    // AI 编辑注释：Reconciliation 页面主对象是 approval_transaction_matches。
    // 页面可以展示关联交易和审批单，但不能再调用交易列表 API 或复用交易汇总卡。
    expect(pageSource).toContain("fetchReconciliationWorkbench");
    expect(pageSource).toContain("snapshot?.summary");
    expect(pageSource).toContain("toReconciliationWorkbenchMetrics");
    expect(pageSource).toContain("approval_transaction_matches");
    expect(pageSource).toContain('to={`/app/artifacts/transactions/${item.transaction_id}`}');
    expect(pageSource).toContain('to={`/app/approvals/${item.approval_ticket_id}`}');
    expect(pageSource).not.toContain("buildReconciliationWorkbenchMetrics(snapshot?.items");
    expect(pageSource).not.toContain("snapshot?.items ?? []");
    expect(pageSource).not.toContain("fetchTransactions");
    expect(pageSource).not.toContain("buildTransactionOverviewMetrics");
    expect(pageSource).not.toContain("Income");
    expect(pageSource).not.toContain("Expenses");
    expect(pageSource).not.toContain("Net");
  });
});
