import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("desktop approvals workspace tabs source contract", () => {
  it("keeps Pending and Approvals as tabs inside the desktop Approvals workspace", () => {
    const tabsPath = `${projectRoot}src/components/workspace/approvals-workspace-tabs.tsx`;

    expect(existsSync(tabsPath)).toBe(true);

    const tabsSource = readProjectFile("src/components/workspace/approvals-workspace-tabs.tsx");
    const pendingPage = readProjectFile("src/app/app/pending/page.tsx");
    const approvalsPage = readProjectFile("src/app/app/approvals/page.tsx");
    const teamsApprovalsPage = readProjectFile("src/app/teams/approvals/page.tsx");
    const workspaceShell = readProjectFile("src/components/workspace/workspace-shell.tsx");

    // AI 编辑注释：左侧导航合并后，两个历史桌面路由仍要共用同一组页内标签。
    // 这样 Dashboard、通知和旧书签继续能进 `/app/pending`，但用户在页面内会看到
    // Pending / Approvals 是同一个 Approvals 工作区下的两个子视图。
    expect(tabsSource).toContain('href: "/app/pending"');
    expect(tabsSource).toContain('href: "/app/approvals"');
    expect(tabsSource).toContain('aria-current={tab.active ? "page" : undefined}');
    expect(tabsSource).toContain('useTranslations("navigation")');
    expect(tabsSource).toContain("fetchApprovalTickets");
    expect(tabsSource).toContain('scope: "action_required"');
    expect(tabsSource).toContain("pageSize: 1");
    expect(tabsSource).toContain("approvalActionRequiredCount");
    expect(tabsSource).toContain("ApprovalsWorkspaceTabCountBadge");
    expect(tabsSource).toContain("relative inline-flex");
    expect(tabsSource).toContain("absolute -right-1 -top-1");
    expect(tabsSource).toContain("inline-flex min-h-10 items-center rounded-full");
    expect(tabsSource).toContain("bg-[#111111] text-white");
    expect(tabsSource).not.toContain("border-b border-[#dfe6ef] pb-3");
    expect(pendingPage).toContain("headerAfter={<ApprovalsWorkspaceTabs activeTab={DESKTOP_APPROVALS_PENDING_TAB} />}");
    expect(pendingPage).toContain("DESKTOP_APPROVALS_PENDING_TAB");
    expect(approvalsPage).toContain("headerAfter={<ApprovalsWorkspaceTabs activeTab={DESKTOP_APPROVALS_LIST_TAB} />}");
    expect(approvalsPage).toContain("DESKTOP_APPROVALS_LIST_TAB");
    expect(approvalsPage).toContain("headerAfter?: ReactNode");
    expect(approvalsPage).toContain("{headerAfter ? headerAfter : null}");
    expect(pendingPage).not.toContain("<ApprovalsWorkspaceTabs activeTab={DESKTOP_APPROVALS_PENDING_TAB}>");
    expect(approvalsPage).not.toContain("<ApprovalsWorkspaceTabs activeTab={DESKTOP_APPROVALS_LIST_TAB}>");

    // AI 编辑注释：Teams Approvals 是独立 Teams tab，不共享桌面左侧导航。
    // 它应继续渲染审批列表内容本身，避免出现指向 `/app/pending` 的桌面内页标签。
    expect(teamsApprovalsPage).toContain("ApprovalListContent");
    expect(teamsApprovalsPage).not.toContain("<ApprovalListPage");

    // AI 编辑注释：`/app/pending` 仍是可访问深链，但侧栏 active 态已经归并到
    // `/app/approvals`。审批详情继续依赖 startsWith(`/app/approvals/`) 的既有规则，
    // 不需要改详情页或审批路由来表达新的一级导航归属。
    expect(workspaceShell).toContain('hrefPath === "/app/pending" && location.pathname.startsWith("/app/approvals")');
    expect(workspaceShell).toContain('location.pathname.startsWith(`${hrefPath}/`)');
  });
});
