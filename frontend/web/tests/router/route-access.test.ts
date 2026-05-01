import { describe, expect, it } from "vitest";

import {
  canAccessRoute,
  getDefaultAppLandingPath,
  getLoginRedirectPath,
  isPublicRoute,
  routeAccessRules,
  type WebAuthContext,
} from "@/router/route-access";

const baseAuthContext: WebAuthContext = {
  allowed_actions: ["task.view_self"],
  role: "employee",
};

describe("route access configuration", () => {
  it("keeps public routes accessible without auth", () => {
    expect(isPublicRoute("/login")).toBe(true);
    expect(isPublicRoute("/activate")).toBe(true);
    expect(isPublicRoute("/teams/access-denied")).toBe(true);
    expect(isPublicRoute("/teams/auth-unavailable")).toBe(true);
    expect(canAccessRoute("/teams/access-denied", null)).toEqual({ status: "allowed" });
    expect(canAccessRoute("/teams/auth-unavailable", null)).toEqual({ status: "allowed" });
  });

  it("blocks desktop from rendering invitation and activation public pages", () => {
    // 中文注释：`/activate` 与 `/demo/invite` 仍是 Web 邀请链路的公开入口；
    // 但 Tauri Desktop 宿主只承接已登录工作台，不应打开企业邀请、激活或运营发送页。
    // 这里用纯路由决策守住这个端边界，避免以后新增 public route 时让桌面端绕过壳层语义。
    expect(canAccessRoute("/activate?token=magic-token", null, { clientSurface: "web" })).toEqual({
      status: "allowed",
    });
    expect(canAccessRoute("/activate?token=magic-token", null, { clientSurface: "desktop" })).toEqual({
      redirectTo: "/login",
      status: "blocked_on_surface",
      surface: "desktop",
    });
    expect(canAccessRoute("/demo/invite", baseAuthContext, { clientSurface: "desktop" })).toEqual({
      redirectTo: "/app/pending",
      status: "blocked_on_surface",
      surface: "desktop",
    });
  });

  it("treats the root route as the authenticated workspace entry", () => {
    // 中文注释：`/` 不再承载 demo route index 页面。它必须先经过登录态恢复；
    // 未登录用户进入邮箱登录，已登录用户再由 app-router 复用默认工作台 helper
    // 按角色与 allowed_actions 分流，避免根路径绕过 PRD06 的默认入口规则。
    expect(isPublicRoute("/")).toBe(false);
    expect(canAccessRoute("/", null)).toEqual({
      status: "requires_login",
      redirectTo: "/login?next=%2F",
    });
    expect(canAccessRoute("/", baseAuthContext)).toEqual({ status: "allowed" });
  });

  it("keeps activation as the only configured public company setup entry", () => {
    // 企业激活和 company setup 共用 /activate 状态机，路由配置不能再保留
    // /setup/company，否则后续维护者容易重新引入二次邀请码校验。
    expect(routeAccessRules.some((rule) => rule.pattern === "/activate")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/setup/company")).toBe(false);
  });

  it("requires login for protected routes before checking permissions", () => {
    expect(canAccessRoute("/app/dashboard", null)).toEqual({
      status: "requires_login",
      redirectTo: "/login?next=%2Fapp%2Fdashboard",
    });
    expect(canAccessRoute("/teams/approvals", null)).toEqual({
      status: "requires_login",
      redirectTo: "/teams/auth-unavailable",
    });
    expect(canAccessRoute("/teams/tasks", null)).toEqual({
      status: "requires_login",
      redirectTo: "/teams/auth-unavailable",
    });
  });

  it("restricts dashboard to finance and owner desktop roles", () => {
    expect(canAccessRoute("/app/dashboard", baseAuthContext)).toMatchObject({
      status: "denied",
      reason: "missing_permission",
      currentRole: "employee",
      requiredRoles: ["finance", "owner"],
    });

    expect(
      canAccessRoute("/app/dashboard", {
        ...baseAuthContext,
        role: "department_head",
      }),
    ).toMatchObject({
      status: "denied",
      reason: "missing_permission",
      currentRole: "department_head",
      requiredRoles: ["finance", "owner"],
    });

    expect(
      canAccessRoute("/app/dashboard", {
        ...baseAuthContext,
        role: "finance",
      }),
    ).toEqual({ status: "allowed" });

    expect(
      canAccessRoute("/app/dashboard", {
        ...baseAuthContext,
        role: "owner",
      }),
    ).toEqual({ status: "allowed" });

    expect(canAccessRoute("/teams/settings", baseAuthContext)).toEqual({ status: "allowed" });
  });

  it("derives the desktop landing path from role-aware workspace access", () => {
    expect(getDefaultAppLandingPath(baseAuthContext)).toBe("/app/pending");
    expect(
      getDefaultAppLandingPath({
        ...baseAuthContext,
        role: "department_head",
      }),
    ).toBe("/app/pending");
    expect(
      getDefaultAppLandingPath({
        ...baseAuthContext,
        role: "finance",
      }),
    ).toBe("/app/pending");
    expect(
      getDefaultAppLandingPath({
        ...baseAuthContext,
        allowed_actions: [],
        role: "finance",
      }),
    ).toBe("/app/dashboard");
    expect(
      getDefaultAppLandingPath({
        ...baseAuthContext,
        allowed_actions: ["team.manage"],
        role: "owner",
      }),
    ).toBe("/app/dashboard");
    expect(
      getDefaultAppLandingPath({
        ...baseAuthContext,
        allowed_actions: [],
        role: "external_reviewer",
      }),
    ).toBe("/app/chat");
  });

  it("allows finance-capable desktop roles to enter the transactions workspace", () => {
    // 中文注释：去掉 permission package 以后，Artifacts 入口必须直接绑定
    // 角色和 finance 处理动作，而不是继续依赖已经废弃的 package 名称。
    expect(
      canAccessRoute("/app/artifacts/transactions", {
        ...baseAuthContext,
        allowed_actions: ["classification.run", "classification.reclassify"],
        role: "owner",
      }),
    ).toEqual({ status: "allowed" });

    expect(
      canAccessRoute("/app/artifacts/transactions", {
        ...baseAuthContext,
        allowed_actions: ["classification.run", "classification.reclassify"],
        role: "finance",
      }),
    ).toEqual({ status: "allowed" });
  });

  it("protects reconciliation as a dedicated approval-transaction match workspace", () => {
    // AI 编辑注释：Reconciliation 入口不再是 transactions 的查询参数别名。
    // 它读取 `approval_transaction_matches` 队列，因此前端路由守卫必须显式要求
    // 对账动作，避免只有分类权限的用户看到人工对账工作台。
    expect(canAccessRoute("/app/artifacts/reconciliation", baseAuthContext)).toMatchObject({
      status: "denied",
      reason: "missing_permission",
      currentRole: "employee",
      requiredRoles: ["finance", "owner"],
      requiredAnyActions: ["reconciliation.run"],
      requiredAllActions: [],
    });
    expect(
      canAccessRoute("/app/artifacts/reconciliation", {
        ...baseAuthContext,
        allowed_actions: ["classification.run"],
        role: "finance",
      }),
    ).toMatchObject({
      status: "denied",
      reason: "missing_permission",
      requiredAnyActions: ["reconciliation.run"],
    });
    expect(
      canAccessRoute("/app/artifacts/reconciliation", {
        ...baseAuthContext,
        allowed_actions: ["reconciliation.run"],
        role: "finance",
      }),
    ).toEqual({ status: "allowed" });
  });

  it("protects posting flow with posting.view and never falls back to posting.run", () => {
    // AI 编辑注释：Posting Flow 是只读财务状态总览，但它展示正式账务阶段。
    // route guard 必须要求读取权限 `posting.view`；只有执行权限 `posting.run`
    // 的 session 不能因此获得列表或详情读取能力。
    expect(canAccessRoute("/app/artifacts/posting-flow", baseAuthContext)).toMatchObject({
      status: "denied",
      reason: "missing_permission",
      currentRole: "employee",
      requiredAnyActions: ["posting.view"],
      requiredAllActions: [],
    });
    expect(
      canAccessRoute("/app/artifacts/posting-flow", {
        ...baseAuthContext,
        allowed_actions: ["posting.run"],
        role: "finance",
      }),
    ).toMatchObject({
      status: "denied",
      reason: "missing_permission",
      requiredAnyActions: ["posting.view"],
    });
    expect(
      canAccessRoute("/app/artifacts/posting-flow/approval_ticket_1", {
        ...baseAuthContext,
        allowed_actions: ["posting.run"],
        role: "finance",
      }),
    ).toMatchObject({
      status: "denied",
      reason: "missing_permission",
      requiredAnyActions: ["posting.view"],
    });
    expect(
      canAccessRoute("/app/artifacts/posting-flow/approval_ticket_1", {
        ...baseAuthContext,
        allowed_actions: ["posting.view"],
        role: "finance",
      }),
    ).toEqual({ status: "allowed" });
  });

  it("does not configure the old transactions query shortcut as a route", () => {
    expect(routeAccessRules.some((rule) => rule.pattern === "/app/artifacts/reconciliation")).toBe(true);
    expect(
      routeAccessRules.some(
        (rule) => rule.pattern === "/app/artifacts/transactions?reconciliation_status=Missing_Approval",
      ),
    ).toBe(false);
  });

  it("lets department heads open invoice detail from an approval without exposing the invoice list", () => {
    // 中文注释：审批详情里的 View 会落到单张 invoice detail 路由。
    // 部门负责人需要核对审批材料，但不应因此获得整个财务凭证列表入口。
    const departmentHeadContext: WebAuthContext = {
      allowed_actions: ["approval.approve", "approval.reject", "approval.return", "task.view_self"],
      role: "department_head",
    };

    expect(canAccessRoute("/app/artifacts/invoices/invoice-123", departmentHeadContext)).toEqual({
      status: "allowed",
    });
    expect(canAccessRoute("/app/artifacts/invoices", departmentHeadContext)).toMatchObject({
      status: "denied",
      reason: "missing_permission",
      currentRole: "department_head",
      requiredRoles: ["finance", "owner"],
      requiredAnyActions: [
        "ocr.confirm",
        "ocr.correct",
        "classification.run",
        "classification.reclassify",
        "reconciliation.run",
      ],
    });
  });

  it("lets employees open invoice detail only through an approval evidence context", () => {
    const approvalOriginHref = (
      "/app/artifacts/invoices/invoice-123?source=approvals"
      + "&return_to=%2Fapp%2Fapprovals%2Femployee%2Fdraft%2Fapproval_abc"
      + "&approval_ticket_id=approval_abc"
    );
    const teamsApprovalOriginHref = (
      "/app/artifacts/invoices/invoice-123?source=approvals"
      + "&return_to=%2Fteams%2Fapprovals%2Femployee%2Fdraft%2Fapproval_abc"
      + "&approval_ticket_id=approval_abc"
    );

    expect(canAccessRoute("/app/approvals/employee/draft/approval_abc", baseAuthContext)).toEqual({ status: "allowed" });
    expect(canAccessRoute(approvalOriginHref, baseAuthContext)).toEqual({ status: "allowed" });
    expect(canAccessRoute(teamsApprovalOriginHref, baseAuthContext)).toEqual({ status: "allowed" });
    expect(canAccessRoute("/app/artifacts/invoices/invoice-123", baseAuthContext)).toMatchObject({
      status: "denied",
      reason: "missing_permission",
      currentRole: "employee",
      requiredRoles: ["finance", "owner", "department_head"],
    });
  });

  it("protects the PCG settings route with the same team.manage gate", () => {
    expect(canAccessRoute("/app/settings/pcg", baseAuthContext)).toMatchObject({
      status: "denied",
      reason: "missing_permission",
      currentRole: "employee",
      requiredRoles: [],
      requiredAnyActions: ["team.manage"],
      requiredAllActions: [],
    });

    expect(
      canAccessRoute("/app/settings/pcg", {
        ...baseAuthContext,
        allowed_actions: ["team.manage"],
        role: "owner",
      }),
    ).toEqual({ status: "allowed" });
  });

  it("protects the bank account settings route with the same team.manage gate", () => {
    expect(canAccessRoute("/app/settings/bank-accounts", baseAuthContext)).toMatchObject({
      status: "denied",
      reason: "missing_permission",
      currentRole: "employee",
      requiredRoles: [],
      requiredAnyActions: ["team.manage"],
      requiredAllActions: [],
    });

    expect(
      canAccessRoute("/app/settings/bank-accounts", {
        ...baseAuthContext,
        allowed_actions: ["team.manage"],
        role: "owner",
      }),
    ).toEqual({ status: "allowed" });
  });

  it("protects the accounting profile route for finance or management users", () => {
    // 中文注释：会计画像和规则库都已经移除旧 permission package 口径。
    // 前端路由守卫必须改为消费正式 action，防止页面权限和后端 auth policy 再次分叉。
    expect(canAccessRoute("/app/settings/accounting-profile", baseAuthContext)).toMatchObject({
      status: "denied",
      reason: "missing_permission",
      currentRole: "employee",
      requiredRoles: [],
      requiredAnyActions: ["memory.rule_write", "team.manage"],
      requiredAllActions: [],
    });

    expect(
      canAccessRoute("/app/settings/accounting-profile", {
        ...baseAuthContext,
        allowed_actions: ["memory.rule_write"],
        role: "finance",
      }),
    ).toEqual({ status: "allowed" });

    expect(
      canAccessRoute("/app/settings/accounting-profile", {
        ...baseAuthContext,
        allowed_actions: ["team.manage"],
        role: "owner",
      }),
    ).toEqual({ status: "allowed" });
  });

  it("protects the rules management route with memory.rule_write", () => {
    expect(canAccessRoute("/app/settings/rules", baseAuthContext)).toMatchObject({
      status: "denied",
      reason: "missing_permission",
      currentRole: "employee",
      requiredRoles: [],
      requiredAnyActions: ["memory.rule_write"],
      requiredAllActions: [],
    });

    expect(
      canAccessRoute("/app/settings/rules", {
        ...baseAuthContext,
        allowed_actions: ["memory.rule_write"],
        role: "finance",
      }),
    ).toEqual({ status: "allowed" });
  });

  it("uses centralized route configuration for workspace and teams surfaces", () => {
    const workspaceSettingsPatterns = routeAccessRules
      .map((rule) => rule.pattern)
      .filter((pattern) => pattern.startsWith("/app/settings/"));

    expect(routeAccessRules.some((rule) => rule.pattern === "/tasks/:id")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/app/tasks/:id")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/app/approvals")).toBe(true);
    expect(workspaceSettingsPatterns).toEqual([
      "/app/settings/accounting-profile",
      "/app/settings/bank-accounts",
      "/app/settings/company",
      "/app/settings/rules",
      "/app/settings/pcg",
    ]);
    expect(routeAccessRules.some((rule) => rule.pattern === "/app/settings/bank-accounts")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/app/settings/pcg")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/app/settings/accounting-profile")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/app/settings/rules")).toBe(true);
    // 中文注释：公开版裁剪 forecast 路由，集中路由表不得再登记该入口。
    expect(routeAccessRules.some((rule) => rule.pattern.startsWith("/app/artifacts/forecast"))).toBe(false);
    expect(routeAccessRules.some((rule) => rule.pattern === "/app/artifacts/reconciliation")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/app/artifacts/posting-flow")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/app/artifacts/posting-flow/:ticketId")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/teams/dashboard")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/teams/access-denied")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/teams/auth-unavailable")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/teams/approvals")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/teams/approvals/:id")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/teams/approvals/draft/:id")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/teams/approvals/:role/:id")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/teams/approvals/:role/draft/:id")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/teams/settings")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/teams/tasks")).toBe(true);
    expect(routeAccessRules.some((rule) => rule.pattern === "/teams/tasks/:id")).toBe(true);
    expect(canAccessRoute("/teams/dashboard", baseAuthContext)).toEqual({
      status: "allowed",
    });
    expect(canAccessRoute("/teams/approvals", baseAuthContext)).toEqual({
      status: "allowed",
    });
    expect(canAccessRoute("/teams/approvals/approval_pending_finance_1", baseAuthContext)).toEqual({
      status: "allowed",
    });
    expect(canAccessRoute("/teams/approvals/employee/draft/approval_abc", baseAuthContext)).toEqual({
      status: "allowed",
    });
    expect(canAccessRoute("/teams/approvals/department_head/approval_abc", baseAuthContext)).toEqual({
      status: "allowed",
    });
    expect(canAccessRoute("/teams/tasks/ocr-task-exp-118-v1", baseAuthContext)).toEqual({
      status: "allowed",
    });
    expect(canAccessRoute("/tasks/job-legacy-1", baseAuthContext)).toEqual({
      status: "allowed",
    });
    expect(canAccessRoute("/app/tasks/job-legacy-1", baseAuthContext)).toEqual({
      status: "allowed",
    });
    expect(canAccessRoute("/app/approvals", baseAuthContext)).toEqual({
      status: "allowed",
    });
  });

  it("keeps Teams access-denied outside the login redirect loop", () => {
    expect(canAccessRoute("/teams/access-denied", null)).toEqual({ status: "allowed" });
    expect(canAccessRoute("/teams/auth-unavailable", null)).toEqual({ status: "allowed" });
  });

  it("encodes current role and required permissions in no-permission redirects", () => {
    const decision = canAccessRoute("/app/settings/pcg", baseAuthContext);
    expect(decision.status).toBe("denied");
    if (decision.status !== "denied" || decision.reason !== "missing_permission") {
      throw new Error("expected missing_permission decision");
    }

    const url = new URL(`http://localhost${decision.redirectTo}`);
    expect(url.pathname).toBe("/no-permission");
    expect(url.searchParams.get("reason")).toBe("missing_permission");
    expect(url.searchParams.get("current_role")).toBe("employee");
    expect(url.searchParams.get("required_any_actions")).toBe("team.manage");
  });

  it("builds stable login redirects for nested paths", () => {
    expect(getLoginRedirectPath("/app/artifacts/reports/rpt-march-2026")).toBe(
      "/login?next=%2Fapp%2Fartifacts%2Freports%2Frpt-march-2026",
    );
    expect(
      getLoginRedirectPath("/teams/tasks?teams_host=1&teams_login_hint=member%40keeya.example.com"),
    ).toBe(
      "/login?next=%2Fteams%2Ftasks%3Fteams_host%3D1%26teams_login_hint%3Dmember%2540keeya.example.com",
    );
  });
});
