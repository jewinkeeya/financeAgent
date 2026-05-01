import type { AllowedAction, AppRole, AuthSessionContext } from "@keeya/contracts";
import { matchPath } from "react-router-dom";

import { isApprovalOriginInvoiceDetailRoute } from "@/lib/invoice-detail-navigation";

export type WebAuthContext = {
  allowed_actions: AllowedAction[];
  role: AppRole;
};

export type RouteClientSurface = "desktop" | "web";

export type RouteAccessRule = {
  access: "activation" | "authenticated" | "permissioned" | "public";
  allActions?: AllowedAction[];
  allowRoles?: AppRole[];
  anyActions?: AllowedAction[];
  contextualAllow?: (routeUrl: URL, authContext: WebAuthContext) => boolean;
  pattern: string;
  redirectTo?: string;
};

// AI 编辑注释：PRD06 与独立版 PRD 11.4/11.6 都把 Desktop Dashboard 限定为
// “财务执行者 + 管理者”视角。这里把角色白名单单独提出来，确保 route guard、
// 左侧导航和后续默认入口 helper 都能复用同一份真相，而不是在各个页面里散落
// `role === "owner"` 之类的局部判断。
const DASHBOARD_ROLES: AppRole[] = ["finance", "owner"];
const FINANCE_OPERATION_ROLES: AppRole[] = ["finance", "owner"];
const FINANCE_PROCESSING_ACTIONS: AllowedAction[] = [
  "ocr.confirm",
  "ocr.correct",
  "classification.run",
  "classification.reclassify",
  "reconciliation.run",
];
const FINANCE_REPORTING_ACTIONS: AllowedAction[] = [
  "report.generate",
  "report.export",
  "analysis.query",
];
const APPROVAL_REVIEW_ACTIONS: AllowedAction[] = [
  "approval.approve",
  "approval.reject",
  "approval.return",
];
const INVOICE_DETAIL_ROLES: AppRole[] = ["finance", "owner", "department_head"];
const INVOICE_DETAIL_ACTIONS: AllowedAction[] = [
  ...FINANCE_PROCESSING_ACTIONS,
  ...APPROVAL_REVIEW_ACTIONS,
];

export type RouteAccessDecision =
  | { status: "allowed" }
  | {
      status: "denied";
      reason: "missing_permission";
      redirectTo: string;
      currentRole: AppRole;
      requiredAllActions: AllowedAction[];
      requiredAnyActions: AllowedAction[];
      requiredRoles: AppRole[];
    }
  | { status: "denied"; reason: "route_not_configured"; redirectTo: string }
  | { status: "blocked_on_surface"; surface: "desktop"; redirectTo: string }
  | { status: "requires_activation"; redirectTo: string }
  | { status: "requires_login"; redirectTo: string };

export type RouteAccessOptions = {
  clientSurface?: RouteClientSurface;
};

export const routeAccessRules: RouteAccessRule[] = [
  // AI 编辑注释：根路径不再是 demo route index，而是 Web/Desktop 的认证入口。
  // 未登录用户先回到邮箱登录；已登录用户由 app-router 继续复用
  // `getDefaultAppLandingPath`，按 PRD06 的角色与 allowed_actions 默认落点分流。
  { pattern: "/", access: "authenticated" },
  { pattern: "/login", access: "public" },
  // 邀请码验证和 company setup 共用此公开入口，保持访问策略与页面状态机一致。
  { pattern: "/activate", access: "public" },
  { pattern: "/demo/invite", access: "public" },
  { pattern: "/no-permission", access: "public" },
  { pattern: "/teams/access-denied", access: "public" },
  { pattern: "/teams/auth-unavailable", access: "public" },
  // 历史任务 deeplink 仍可能直接打开 `/tasks/{job_id}`；这里先放行到重定向页，
  // 再由前端统一跳转到新的 `/app/tasks/:id` 详情路由。
  { pattern: "/tasks/:id", access: "permissioned", anyActions: ["task.view_self"] },
  { pattern: "/app", access: "authenticated" },
  { pattern: "/app/chat", access: "authenticated" },
  // AI 编辑注释：Dashboard 是经营摘要入口，不是所有已登录 desktop 角色的公共首页。
  // 员工和负责人即使能进入 Pending / Approvals，也不应通过手输 URL 或旧书签绕过
  // 左侧导航约束直接看到 Dashboard，因此这里必须升级成显式角色门禁。
  { pattern: "/app/dashboard", access: "permissioned", allowRoles: DASHBOARD_ROLES },
  { pattern: "/app/pending", access: "permissioned", anyActions: ["task.view_self"] },
  { pattern: "/app/tasks/:id", access: "permissioned", anyActions: ["task.view_self"] },
  // 中文注释：审批单列表只是审批任务/通知投影的查找入口，不推进审批状态。
  // 权限口径与审批详情保持同一组最小可见动作，避免列表可见但详情被挡住的割裂体验。
  {
    pattern: "/app/approvals",
    access: "permissioned",
    anyActions: ["approval.approve", "approval.reject", "approval.return", "expense.supplement", "task.view_self"],
  },
  {
    pattern: "/app/approvals/:id",
    access: "permissioned",
    anyActions: ["approval.approve", "approval.reject", "approval.return", "expense.supplement", "task.view_self"],
  },
  {
    pattern: "/app/approvals/draft/:id",
    access: "permissioned",
    anyActions: ["approval.approve", "approval.reject", "approval.return", "expense.supplement", "task.view_self"],
  },
  {
    pattern: "/app/approvals/:role/:id",
    access: "permissioned",
    anyActions: ["approval.approve", "approval.reject", "approval.return", "expense.supplement", "task.view_self"],
  },
  {
    pattern: "/app/approvals/:role/draft/:id",
    access: "permissioned",
    anyActions: ["approval.approve", "approval.reject", "approval.return", "expense.supplement", "task.view_self"],
  },
  // 中文注释：permission package 移除后，Artifacts 路由必须直接依赖正式角色
  // 与 finance 处理动作，避免继续通过已废弃的 package 名称表达“财务能力”。
  // 中文注释：公开版不包含财务测算模块，route guard 不再登记 forecast 路由。
  // 这样即使旧 deeplink 或模型返回旧入口，React Router 也只能落到 NotFound，
  // 避免公开构建继续暴露已裁剪模块的可访问页面。
  { pattern: "/app/artifacts/invoices", access: "permissioned", allowRoles: FINANCE_OPERATION_ROLES, anyActions: FINANCE_PROCESSING_ACTIONS },
  // 单张凭证详情也是审批材料核对入口。部门负责人从审批单点击 View 时，
  // 只需要读取当前材料，不进入凭证列表或财务处理队列；员工只有从自己的审批上下文
  // 进入时才放行，后端仍会再次校验 approval_ticket_id 和 invoice 的绑定关系。
  {
    pattern: "/app/artifacts/invoices/:id",
    access: "permissioned",
    allowRoles: INVOICE_DETAIL_ROLES,
    anyActions: INVOICE_DETAIL_ACTIONS,
    contextualAllow: canViewInvoiceDetailFromApprovalContext,
  },
  {
    pattern: "/app/artifacts/transactions",
    access: "permissioned",
    allowRoles: FINANCE_OPERATION_ROLES,
    anyActions: FINANCE_PROCESSING_ACTIONS,
  },
  {
    pattern: "/app/artifacts/transactions/:id",
    access: "permissioned",
    allowRoles: FINANCE_OPERATION_ROLES,
    anyActions: FINANCE_PROCESSING_ACTIONS,
  },
  {
    pattern: "/app/artifacts/reconciliation",
    access: "permissioned",
    allowRoles: FINANCE_OPERATION_ROLES,
    anyActions: ["reconciliation.run"],
  },
  // AI 编辑注释：Posting Flow 是只读账务流程页，权限边界必须独立于执行过账动作。
  // 这里仅要求 `posting.view`，明确不把 `posting.run` 当读取 fallback，避免能执行任务
  // 的 session 自动获得审批单账务状态总览的浏览权限。
  {
    pattern: "/app/artifacts/posting-flow",
    access: "permissioned",
    anyActions: ["posting.view"],
  },
  {
    pattern: "/app/artifacts/posting-flow/:ticketId",
    access: "permissioned",
    anyActions: ["posting.view"],
  },
  { pattern: "/app/artifacts/reports", access: "permissioned", anyActions: ["report.generate", "report.export"] },
  { pattern: "/app/artifacts/reports/:id", access: "permissioned", anyActions: ["report.generate", "report.export"] },
  // 中文注释：会计画像会影响行业映射、报表默认值和模板路由诊断，不能再作为
  // “已登录即可见”的普通设置页暴露。旧 permission package 已移除，这里直接复用
  // 正式 action，避免前端 guard 和后端 auth policy 再次出现两套口径。
  {
    pattern: "/app/settings/accounting-profile",
    access: "permissioned",
    anyActions: ["memory.rule_write", "team.manage"],
  },
  { pattern: "/app/settings/bank-accounts", access: "permissioned", anyActions: ["team.manage"] },
  { pattern: "/app/settings/company", access: "authenticated" },
  { pattern: "/app/settings/rules", access: "permissioned", anyActions: ["memory.rule_write"] },
  { pattern: "/app/settings/pcg", access: "permissioned", anyActions: ["team.manage"] },
  // 中文注释：`/teams/dashboard` 只剩历史 deeplink 跳转位，真实内容会立即落到
  // `/teams/tasks`，因此这里复用同一条 `task.view_self` 权限门禁，避免旧链接绕过
  // Personal Tab 的任务可见性约束。
  { pattern: "/teams/dashboard", access: "permissioned", anyActions: ["task.view_self"] },
  // 中文注释：Teams 新增的审批单入口只承接审批单列表浏览和跳转。
  // 权限口径与桌面 `/app/approvals` 保持一致，避免同一成员在 Web 可看审批单、
  // 进到 Teams Personal Tab 却被误挡住。
  {
    pattern: "/teams/approvals",
    access: "permissioned",
    anyActions: ["approval.approve", "approval.reject", "approval.return", "expense.supplement", "task.view_self"],
  },
  {
    pattern: "/teams/approvals/:id",
    access: "permissioned",
    anyActions: ["approval.approve", "approval.reject", "approval.return", "expense.supplement", "task.view_self"],
  },
  // Teams 审批详情也支持 role/draft 路径语义，和 Web 入口保持一致；
  // 这里仅放行路由形态，真正可见性仍由后端审批 detail/list API 决定。
  {
    pattern: "/teams/approvals/draft/:id",
    access: "permissioned",
    anyActions: ["approval.approve", "approval.reject", "approval.return", "expense.supplement", "task.view_self"],
  },
  {
    pattern: "/teams/approvals/:role/:id",
    access: "permissioned",
    anyActions: ["approval.approve", "approval.reject", "approval.return", "expense.supplement", "task.view_self"],
  },
  {
    pattern: "/teams/approvals/:role/draft/:id",
    access: "permissioned",
    anyActions: ["approval.approve", "approval.reject", "approval.return", "expense.supplement", "task.view_self"],
  },
  { pattern: "/teams/settings", access: "authenticated" },
  { pattern: "/teams/tasks", access: "permissioned", anyActions: ["task.view_self"] },
  { pattern: "/teams/tasks/:id", access: "permissioned", anyActions: ["task.view_self"] },
  { pattern: "*", access: "public" },
];

const DESKTOP_BLOCKED_INVITATION_ROUTE_PATTERNS = ["/activate", "/demo/invite"];

export function canAccessRoute(
  pathname: string,
  authContext: WebAuthContext | null,
  options: RouteAccessOptions = {},
): RouteAccessDecision {
  const routeUrl = toRouteAccessUrl(pathname);
  const clientSurface = options.clientSurface ?? "web";

  if (clientSurface === "desktop" && isDesktopBlockedInvitationRoute(routeUrl.pathname)) {
    // 中文注释：Desktop 是登录后的工作台宿主，不承接运营邀请发送、企业 Magic Link
    // 激活或备用邀请码校验页。这里在统一路由访问层拦截，确保页面懒加载之前就被收敛；
    // 未登录桌面回到邮箱登录，已登录桌面回到当前角色允许的默认工作台。
    return {
      redirectTo: authContext ? getDefaultAppLandingPath(authContext) : "/login",
      status: "blocked_on_surface",
      surface: "desktop",
    };
  }

  const rule = matchRouteAccessRule(routeUrl.pathname);

  if (!rule) {
    return {
      status: "denied",
      reason: "route_not_configured",
      redirectTo: buildNoPermissionRedirect({
        reason: "route_not_configured",
      }),
    };
  }

  if (rule.access === "public") {
    return { status: "allowed" };
  }

  if (rule.access === "activation") {
    return {
      status: "requires_activation",
      redirectTo: rule.redirectTo ?? "/activate",
    };
  }

  if (!authContext) {
    if (pathname.startsWith("/teams")) {
      // 中文注释：Teams Personal Tab 的产品边界要求“不要再跳 Web 登录/激活页”。
      // 因此当 `/teams/*` 缺少可恢复的 auth context 时，这里直接把未登录态
      // 收敛到 Teams 内部的认证失败页，而不是生成 `/login?next=...`。
      return {
        status: "requires_login",
        redirectTo: "/teams/auth-unavailable",
      };
    }

    return {
      status: "requires_login",
      redirectTo: getLoginRedirectPath(pathname),
    };
  }

  if (rule.access === "authenticated") {
    return { status: "allowed" };
  }

  const permissionCheck = evaluatePermissionGate(rule, authContext, routeUrl);
  if (permissionCheck.allowed) {
    return { status: "allowed" };
  }

  // 路由拦截页需要可解释信息，便于用户理解“当前角色为什么进不去、应切换成什么角色”。
  // 这里把缺失角色和缺失动作编码到 query，NoPermission 页面可直接读取展示。
  return {
    status: "denied",
    reason: "missing_permission",
    redirectTo: buildNoPermissionRedirect({
      currentRole: authContext.role,
      reason: "missing_permission",
      requiredAllActions: permissionCheck.requiredAllActions,
      requiredAnyActions: permissionCheck.requiredAnyActions,
      requiredRoles: permissionCheck.requiredRoles,
    }),
    currentRole: authContext.role,
    requiredAllActions: permissionCheck.requiredAllActions,
    requiredAnyActions: permissionCheck.requiredAnyActions,
    requiredRoles: permissionCheck.requiredRoles,
  };
}

export function toWebAuthContext(authContext: AuthSessionContext): WebAuthContext {
  // 路由守卫只消费最小权限切片，不应该直接绑死完整的 session 响应结构。
  // 这里统一把 `/auth/context` 的结构化结果裁剪成 guard 关心的字段，避免页面权限
  // 判断继续依赖用户资料、company 名称等无关字段。
  return {
    allowed_actions: authContext.permissions.allowed_actions,
    role: authContext.actor.role,
  };
}

export function getLoginRedirectPath(pathname: string) {
  return `/login?next=${encodeURIComponent(pathname)}`;
}

export function isPublicRoute(pathname: string) {
  return matchRouteAccessRule(pathname)?.access === "public";
}

export function isDesktopBlockedInvitationRoute(pathname: string) {
  return DESKTOP_BLOCKED_INVITATION_ROUTE_PATTERNS.some((pattern) =>
    Boolean(matchPath({ end: true, path: pattern }, pathname)),
  );
}

export function getDefaultAppLandingPath(authContext: WebAuthContext) {
  // AI 编辑注释：`/app` 作为 workspace 根路径时，必须把“默认首页”收口到同一 helper。
  // 这里先按 PRD06 的角色默认入口排序，再用现有 route guard 逐个复核真实可访问性，
  // 这样既能保证 `owner -> Dashboard`、`finance -> Pending`，也能在动作集被裁剪时
  // 自动降级到下一个安全页面，避免登录/无权限回跳再次写死到 Dashboard。
  const preferredPathsByRole: Record<AppRole, string[]> = {
    owner: ["/app/dashboard", "/app/pending", "/app/approvals", "/app/chat", "/app/settings/company"],
    finance: ["/app/pending", "/app/dashboard", "/app/approvals", "/app/chat", "/app/settings/company"],
    employee: ["/app/pending", "/app/approvals", "/app/chat", "/app/settings/company"],
    department_head: ["/app/pending", "/app/approvals", "/app/chat", "/app/settings/company"],
    external_reviewer: ["/app/approvals", "/app/pending", "/app/chat", "/app/settings/company"],
    system: ["/app/chat", "/app/settings/company"],
  };

  return (
    preferredPathsByRole[authContext.role].find((pathname) => canAccessRoute(pathname, authContext).status === "allowed") ??
    "/app/chat"
  );
}

export function matchRouteAccessRule(pathname: string) {
  return routeAccessRules.find((rule) =>
    rule.pattern === "*"
      ? true
      : Boolean(matchPath({ end: true, path: rule.pattern }, pathname)),
  );
}

function evaluatePermissionGate(rule: RouteAccessRule, authContext: WebAuthContext, routeUrl: URL) {
  if (rule.contextualAllow?.(routeUrl, authContext)) {
    return {
      allowed: true,
      requiredAllActions: [],
      requiredAnyActions: [],
      requiredRoles: [],
    };
  }

  const allowedActions = new Set(authContext.allowed_actions);

  const requiredAnyActions = !rule.anyActions?.length
    ? []
    : !rule.anyActions.some((action) => allowedActions.has(action))
      ? rule.anyActions
      : [];
  const requiredAllActions = !rule.allActions?.length
    ? []
    : rule.allActions.filter((action) => !allowedActions.has(action));
  const requiredRoles = !rule.allowRoles?.length
    ? []
    : rule.allowRoles.includes(authContext.role)
      ? []
      : rule.allowRoles;

  return {
    allowed:
      requiredAnyActions.length === 0
      && requiredAllActions.length === 0
      && requiredRoles.length === 0,
    requiredAllActions,
    requiredAnyActions,
    requiredRoles,
  };
}

function canViewInvoiceDetailFromApprovalContext(routeUrl: URL, authContext: WebAuthContext) {
  return (
    authContext.allowed_actions.includes("task.view_self")
    && isApprovalOriginInvoiceDetailRoute(routeUrl.searchParams)
  );
}

function toRouteAccessUrl(pathname: string) {
  return new URL(pathname, "https://keeya.local");
}

function buildNoPermissionRedirect(params: {
  reason: "missing_permission" | "route_not_configured";
  currentRole?: AppRole;
  requiredRoles?: AppRole[];
  requiredAnyActions?: AllowedAction[];
  requiredAllActions?: AllowedAction[];
}) {
  const searchParams = new URLSearchParams();
  searchParams.set("reason", params.reason);
  if (params.currentRole) {
    searchParams.set("current_role", params.currentRole);
  }
  if (params.requiredRoles?.length) {
    searchParams.set("required_roles", params.requiredRoles.join(","));
  }
  if (params.requiredAnyActions?.length) {
    searchParams.set("required_any_actions", params.requiredAnyActions.join(","));
  }
  if (params.requiredAllActions?.length) {
    searchParams.set("required_all_actions", params.requiredAllActions.join(","));
  }
  const query = searchParams.toString();
  return query ? `/no-permission?${query}` : "/no-permission";
}
