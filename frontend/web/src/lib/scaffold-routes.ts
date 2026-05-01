export type ScaffoldSurface = "public" | "workspace" | "artifact" | "settings" | "teams";

export type ScaffoldRouteCopyKey =
  | "accountingProfile"
  | "activation"
  | "approvals"
  | "approvalDetail"
  | "bankAccounts"
  | "companySettings"
  | "demoInvite"
  | "invoices"
  | "invoiceDetail"
  | "login"
  | "mainChat"
  | "pending"
  | "reports"
  | "reportDetail"
  | "rulesManagement"
  | "teamsApprovals"
  | "teamsTasks"
  | "teamsTaskDetail"
  | "transactions"
  | "transactionDetail"
  | "dashboard";

export type ScaffoldRoute = {
  path: string;
  copyKey: ScaffoldRouteCopyKey;
  surface: ScaffoldSurface;
};

export const scaffoldRoutes = [
  {
    path: "/demo/invite",
    copyKey: "demoInvite",
    surface: "public",
  },
  // Activation scaffold 代表完整邀请激活流程；company setup 只是其内部状态，不再单独出现在路由清单。
  {
    path: "/activate",
    copyKey: "activation",
    surface: "public",
  },
  {
    path: "/login",
    copyKey: "login",
    surface: "public",
  },
  {
    path: "/app/chat",
    copyKey: "mainChat",
    surface: "workspace",
  },
  {
    path: "/app/dashboard",
    copyKey: "dashboard",
    surface: "workspace",
  },
  {
    path: "/app/pending",
    copyKey: "pending",
    surface: "workspace",
  },
  {
    path: "/app/artifacts/transactions",
    copyKey: "transactions",
    surface: "artifact",
  },
  {
    path: "/app/artifacts/transactions/[id]",
    copyKey: "transactionDetail",
    surface: "artifact",
  },
  {
    path: "/app/artifacts/invoices",
    copyKey: "invoices",
    surface: "artifact",
  },
  {
    path: "/app/artifacts/invoices/[id]",
    copyKey: "invoiceDetail",
    surface: "artifact",
  },
  {
    path: "/app/approvals",
    copyKey: "approvals",
    surface: "workspace",
  },
  {
    path: "/app/approvals/[id]",
    copyKey: "approvalDetail",
    surface: "workspace",
  },
  {
    path: "/app/artifacts/reports",
    copyKey: "reports",
    surface: "artifact",
  },
  {
    path: "/app/artifacts/reports/[id]",
    copyKey: "reportDetail",
    surface: "artifact",
  },
  // 中文注释：公开版不登记 forecast scaffold route；被裁剪模块不能在
  // 占位路由清单中继续出现，否则导航审计和 NotFound 行为会产生两套口径。
  {
    path: "/app/settings/accounting-profile",
    copyKey: "accountingProfile",
    surface: "settings",
  },
  {
    path: "/app/settings/bank-accounts",
    copyKey: "bankAccounts",
    surface: "settings",
  },
  {
    path: "/app/settings/company",
    copyKey: "companySettings",
    surface: "settings",
  },
  {
    path: "/app/settings/rules",
    copyKey: "rulesManagement",
    surface: "settings",
  },
  {
    path: "/teams/approvals",
    // 中文注释：Teams 新增独立 approvals tab 后，脚手架路由也必须显式记录这个入口。
    // 这样路由占位、结构测试和后续 IA 盘点都会把审批单入口视为 Teams 正式信息架构的一部分。
    copyKey: "teamsApprovals",
    surface: "teams",
  },
  {
    path: "/teams/settings",
    copyKey: "companySettings",
    surface: "teams",
  },
  {
    path: "/teams/tasks",
    copyKey: "teamsTasks",
    surface: "teams",
  },
  {
    path: "/teams/tasks/[id]",
    copyKey: "teamsTaskDetail",
    surface: "teams",
  },
] as const satisfies readonly ScaffoldRoute[];

export type ScaffoldRoutePath = (typeof scaffoldRoutes)[number]["path"];

export function getScaffoldRoute(path: ScaffoldRoutePath): ScaffoldRoute {
  const route = scaffoldRoutes.find((item) => item.path === path);

  if (!route) {
    throw new Error(`Unknown scaffold route: ${path}`);
  }

  return route;
}
