import type { ReactNode } from "react";

import {
  canAccessRoute,
  type WebAuthContext,
} from "@/router/route-access";

export type WorkspaceNavItem = {
  icon: "approval" | "chat" | "clock" | "dashboard" | "document" | "pie" | "receipt" | "reconcile" | "settings";
  href: string;
  label: string;
  count?: boolean;
  tone?: "blue" | "green" | "orange" | "purple";
};

export type WorkspaceNavGroup = {
  items: WorkspaceNavItem[];
  label?: string;
  pushToBottom?: boolean;
};

export type WorkspaceTranslator = (key: string) => string;

export function buildWorkspaceNavigation(
  t: WorkspaceTranslator,
  authContext?: WebAuthContext | null,
): WorkspaceNavGroup[] {
  const groups: WorkspaceNavGroup[] = [
    {
      items: [
        { href: "/app/chat", icon: "chat", label: t("mainChat") },
        { href: "/app/dashboard", icon: "dashboard", label: t("dashboard") },
        // AI 编辑注释：桌面侧栏把 Pending 收进 Approvals 工作区后，只保留一个
        // Approvals 一级入口。默认点击进入 Pending 子视图，`count` 仍然承接真实
        // Task Inbox 数字；如果当前角色没有 Pending 权限但能看审批列表，再回落到
        // `/app/approvals`，避免导航可见却落到 no-permission。
        buildApprovalsWorkspaceNavItem(t, authContext),
      ],
    },
    {
      label: t("artifactsGroup"),
      items: [
        { href: "/app/artifacts/transactions", icon: "receipt", label: t("transactions"), tone: "blue" },
        {
          href: "/app/artifacts/reconciliation",
          icon: "reconcile",
          label: t("reconciliation"),
          tone: "green",
        },
        {
          href: "/app/artifacts/posting-flow",
          icon: "reconcile",
          label: t("postingFlow"),
          tone: "blue",
        },
        { href: "/app/artifacts/invoices", icon: "document", label: t("invoices"), tone: "green" },
        { href: "/app/artifacts/reports", icon: "pie", label: t("reports"), tone: "purple" },
      ],
    },
    {
      items: [{ href: "/app/settings/company", icon: "settings", label: t("settings") }],
      pushToBottom: true,
    },
  ];

  if (authContext === undefined) {
    return groups;
  }

  // 中文注释：导航可见性必须消费和 route guard 相同的权限切片。
  // 这样普通员工或只有管理权限的 owner 不会先看到 Artifacts 子菜单、点击后才被
  // `/no-permission` 拦截；同时保留无 authContext 参数时的静态模型输出，方便
  // 架构测试继续验证完整信息架构定义。
  return groups
    .map((group) => ({
      ...group,
      items: group.items.filter((item) => canShowWorkspaceNavItem(item, authContext)),
    }))
    .filter((group) => group.items.length > 0);
}

function buildApprovalsWorkspaceNavItem(
  t: WorkspaceTranslator,
  authContext: WebAuthContext | null | undefined,
): WorkspaceNavItem {
  if (authContext !== undefined && canAccessRoute("/app/pending", authContext).status !== "allowed") {
    return { href: "/app/approvals", icon: "approval", label: t("approvals"), count: true };
  }

  return { href: "/app/pending", icon: "approval", label: t("approvals"), count: true };
}

function canShowWorkspaceNavItem(item: WorkspaceNavItem, authContext: WebAuthContext | null) {
  // AI 编辑注释：侧栏可见性复用 route guard 的正式路由口径。
  // Reconciliation 已经是独立的 approval_transaction_matches 工作台，不再通过
  // transactions query 参数继承权限；这里仍剥掉 query，服务未来普通筛选入口。
  const [accessPath] = item.href.split("?");
  return canAccessRoute(accessPath, authContext).status === "allowed";
}
