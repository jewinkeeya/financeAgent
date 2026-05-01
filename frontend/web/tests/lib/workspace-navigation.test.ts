import { describe, expect, it } from "vitest";

import { buildWorkspaceNavigation } from "../../src/lib/workspace-navigation";
import type { WebAuthContext } from "../../src/router/route-access";

const t = (key: string) => `t:${key}`;

const baseAuthContext: WebAuthContext = {
  allowed_actions: ["task.view_self"],
  role: "employee",
};

const financeAuthContext: WebAuthContext = {
  allowed_actions: ["task.view_self", "analysis.query", "classification.run", "reconciliation.run", "posting.view", "report.generate"],
  role: "finance",
};

function navigationHrefs(groups: ReturnType<typeof buildWorkspaceNavigation>) {
  return groups.flatMap((group) => group.items.map((item) => item.href));
}

describe("workspace navigation model", () => {
  it("uses translated labels while keeping the settings item pinned to the bottom group", () => {
    const groups = buildWorkspaceNavigation(t);

    expect(groups[0].items.map((item) => item.label)).toEqual([
      "t:mainChat",
      "t:dashboard",
      "t:approvals",
    ]);
    expect(groups[0].items.find((item) => item.href === "/app/pending")).toMatchObject({
      count: true,
      icon: "approval",
      label: "t:approvals",
    });
    expect(navigationHrefs(groups)).not.toContain("/app/approvals");
    expect(groups[1].label).toBe("t:artifactsGroup");
    expect(groups[2].pushToBottom).toBe(true);
    expect(groups[2].items[0]).toMatchObject({ href: "/app/settings/company", icon: "settings", label: "t:settings" });
  });

  it("hides dashboard and artifacts for non-finance, non-owner sessions", () => {
    const baseGroups = buildWorkspaceNavigation(t, baseAuthContext);
    const departmentHeadGroups = buildWorkspaceNavigation(t, {
      ...baseAuthContext,
      role: "department_head",
    });

    // 中文注释：PRD 06 将 Dashboard 与 Desktop 壳层的管理视角限定给财务、管理者。
    // 因此员工和负责人即使能进入 Pending / Approvals，也不应在侧栏看到 Dashboard。
    expect(navigationHrefs(baseGroups)).not.toContain("/app/dashboard");
    expect(navigationHrefs(departmentHeadGroups)).not.toContain("/app/dashboard");
    expect(baseGroups.some((group) => group.label === "t:artifactsGroup")).toBe(false);
    expect(departmentHeadGroups.some((group) => group.label === "t:artifactsGroup")).toBe(false);
    expect(navigationHrefs(baseGroups)).toContain("/app/pending");
    expect(navigationHrefs(departmentHeadGroups)).toContain("/app/pending");
    expect(navigationHrefs(baseGroups)).not.toContain("/app/approvals");
    expect(navigationHrefs(departmentHeadGroups)).not.toContain("/app/approvals");
    expect(navigationHrefs(baseGroups)).not.toContain("/app/artifacts/transactions");
    expect(navigationHrefs(baseGroups)).not.toContain("/app/artifacts/transactions?reconciliation_status=Missing_Approval");
    expect(navigationHrefs(baseGroups)).not.toContain("/app/artifacts/reconciliation");
  });

  it("keeps dashboard for owner sessions even without finance artifact access", () => {
    const manageOnlyGroups = buildWorkspaceNavigation(t, {
      ...baseAuthContext,
      allowed_actions: ["task.view_self", "team.manage"],
      role: "owner",
    });

    expect(manageOnlyGroups.some((group) => group.label === "t:artifactsGroup")).toBe(false);
    expect(navigationHrefs(manageOnlyGroups)).toContain("/app/dashboard");
    expect(navigationHrefs(manageOnlyGroups)).not.toContain("/app/artifacts/reports");
  });

  it("opens the merged Approvals entry on Pending when allowed and falls back to Approvals otherwise", () => {
    const pendingCapableGroups = buildWorkspaceNavigation(t, baseAuthContext);
    const approvalOnlyGroups = buildWorkspaceNavigation(t, {
      allowed_actions: ["approval.approve", "approval.reject"],
      role: "external_reviewer",
    });

    // AI 编辑注释：用户要求合并后的左侧 Approvals 默认进入 Pending；
    // 但外部审批人可能只有审批列表/详情权限，没有 task.view_self。
    // 因此默认 href 只在可访问 Pending 时使用 `/app/pending`，否则回落
    // `/app/approvals`，避免单入口点击后被 route guard 拦截。
    expect(navigationHrefs(pendingCapableGroups)).toContain("/app/pending");
    expect(navigationHrefs(pendingCapableGroups)).not.toContain("/app/approvals");
    expect(navigationHrefs(approvalOnlyGroups)).toContain("/app/approvals");
    expect(navigationHrefs(approvalOnlyGroups)).not.toContain("/app/pending");
  });

  it("keeps Artifacts visible for finance sessions that can access artifact routes", () => {
    const groups = buildWorkspaceNavigation(t, financeAuthContext);

    expect(groups[1].label).toBe("t:artifactsGroup");
    expect(navigationHrefs(groups)).toEqual(
      expect.arrayContaining([
        "/app/pending",
        // AI 编辑注释：Pending 已经收进桌面 Approvals 页面内的子标签，
        // 侧栏信息架构只保留一个带待办数字的 Approvals 入口；直接路由仍由
        // `/app/pending` 承接历史深链、Dashboard 下钻和任务通知。
        "/app/artifacts/transactions",
        "/app/artifacts/reconciliation",
        "/app/artifacts/posting-flow",
        "/app/artifacts/invoices",
        "/app/artifacts/reports",
      ]),
    );
    expect(navigationHrefs(groups)).not.toContain("/app/approvals");
    expect(groups[1].items.map((item) => item.label)).toEqual([
      "t:transactions",
      "t:reconciliation",
      "t:postingFlow",
      "t:invoices",
      "t:reports",
    ]);
  });

  it("routes Reconciliation as its own approval-transaction match workspace", () => {
    const groups = buildWorkspaceNavigation(t, financeAuthContext);
    const hrefs = navigationHrefs(groups);

    // AI 编辑注释：Reconciliation 的主对象是 approval_transaction_matches。
    // 左侧导航不能再回到 transactions 查询态，否则用户看到的仍是流水台账，
    // 无法按审批单-流水匹配记录处理人工对账待办。
    expect(hrefs).toContain("/app/artifacts/reconciliation");
    expect(hrefs).not.toContain("/app/artifacts/transactions?reconciliation_status=Missing_Approval");
  });
});
