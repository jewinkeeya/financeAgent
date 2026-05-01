import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("dashboard reports workspace entry", () => {
  it("reads the latest reporting artifact from the reports api instead of demo report fixture data", () => {
    const source = readProjectFile("src/app/app/dashboard/page.tsx");

    // Dashboard 的最新报表入口必须和真正的 reporting workspace 对齐。
    // 这个 source guard 防止后续又回退成读取 workspace-demo-data 里的静态 reports 数组。
    expect(source).toContain('import { fetchReports } from "@/lib/reports-api";');
    expect(source).not.toContain("const latestReport = reports[0];");
  });

  it("reads the pending queue widget from the backend task inbox instead of demo approvals or work items", () => {
    const source = readProjectFile("src/app/app/dashboard/page.tsx");

    // Dashboard 上的待办区必须和 Pending 共用同一个 Inbox 真相源；
    // 一旦重新 import demo approvals/workItems，交付环境就会再次出现伪任务。
    expect(source).toContain('from "@/lib/tasks-api";');
    expect(source).toContain('fetchTaskInbox("desktop")');
    expect(source).not.toContain('from "@/lib/workspace-demo-data";');
    expect(source).not.toContain("const pendingApprovals = approvals.filter");
    expect(source).not.toContain("const visibleWork = workItems.slice");
  });

  it("keeps every month-end status row as a workspace navigation link", () => {
    const source = readProjectFile("src/app/app/dashboard/page.tsx");

    // AI 编辑注释：Month-End Status 是首页流程摘要，不能退化成纯展示状态墙；
    // 四个阶段必须携带目标路由，并由 Link 渲染，方便财务从首页直接进入审批、对账或报表工作区。
    expect(source.match(/href:/g)?.length ?? 0).toBeGreaterThanOrEqual(7);
    expect(source).toContain("href: DASHBOARD_APPROVALS_ROUTE");
    expect(source).toContain("href: DASHBOARD_RECONCILIATION_ROUTE");
    expect(source).toContain('const DASHBOARD_RECONCILIATION_ROUTE = "/app/artifacts/reconciliation";');
    expect(source).not.toContain('"/app/artifacts/transactions?reconciliation_status=Missing_Approval"');
    expect(source).toContain("href: reportHref");
    expect(source).toContain("href: finalHref");
    expect(source).toContain("to={step.href}");
  });
});
