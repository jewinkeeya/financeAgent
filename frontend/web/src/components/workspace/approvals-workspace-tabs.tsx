import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { cn } from "@keeya/ui";

import { useTranslations } from "@/i18n/i18n-provider";
import { fetchApprovalTickets } from "@/lib/approval-api";
import { TASK_INBOX_REFRESH_EVENT } from "@/lib/task-inbox-summary";

type ApprovalsWorkspaceTabId = "approvals" | "pending";

type ApprovalsWorkspaceTabsProps = {
  activeTab: ApprovalsWorkspaceTabId;
};

export function ApprovalsWorkspaceTabs({ activeTab }: ApprovalsWorkspaceTabsProps) {
  const t = useTranslations("navigation");
  const [approvalActionRequiredCount, setApprovalActionRequiredCount] = useState(0);
  const tabs = [
    { active: activeTab === "pending", href: "/app/pending", id: "pending", label: t("pending") },
    { active: activeTab === "approvals", href: "/app/approvals", id: "approvals", label: t("approvals") },
  ] as const;

  useEffect(() => {
    let isMounted = true;

    async function refreshApprovalActionRequiredCount() {
      try {
        // AI 编辑注释：页内子 tab 的 Approvals 数量只表达“待我处理”的审批单，
        // 不能复用 Pending 队列，也不能统计 All/Draft/Reviewed 等回看范围。
        // 这里只请求 pageSize=1 的 action_required 列表并读取 total，
        // 避免为了一个 badge 拉完整审批单列表；approval-api 的 in-flight dedupe
        // 会和侧栏同口径请求复用同一条并发请求。
        const response = await fetchApprovalTickets({
          page: 1,
          pageSize: 1,
          scope: "action_required",
        });
        if (isMounted) {
          setApprovalActionRequiredCount(response.total);
        }
      } catch {
        if (isMounted) {
          setApprovalActionRequiredCount(0);
        }
      }
    }

    void refreshApprovalActionRequiredCount();
    window.addEventListener(TASK_INBOX_REFRESH_EVENT, refreshApprovalActionRequiredCount);
    return () => {
      isMounted = false;
      window.removeEventListener(TASK_INBOX_REFRESH_EVENT, refreshApprovalActionRequiredCount);
    };
  }, []);

  return (
    // AI 编辑注释：左侧导航合并后，Pending 和 Approvals 仍然保留独立路由，
    // 因为 Dashboard、通知和历史深链会继续指向 `/app/pending`，审批详情也继续
    // 以 `/app/approvals` 为 canonical 入口。这里仅渲染标题下方的二级筛选 chips，
    // 不改变任务队列、审批 read model 或任何后端状态边界。
    <nav aria-label={t("approvals")} className="flex flex-wrap items-center gap-2">
      {tabs.map((tab) => (
        <Link
          aria-current={tab.active ? "page" : undefined}
          className={cn(
            "relative inline-flex min-h-10 items-center rounded-full px-4 text-sm font-extrabold transition",
            tab.active
              ? "bg-[#111111] text-white shadow-[0_8px_20px_rgba(17,17,17,0.12)]"
              : "border border-[#e6dccb] bg-[#f7f1e8] text-[#62584d] hover:border-[#d9ccba] hover:bg-[#fffaf2] hover:text-[#111827]",
          )}
          key={tab.id}
          to={tab.href}
        >
          {tab.label}
          {tab.id === "approvals" && approvalActionRequiredCount > 0 ? (
            <ApprovalsWorkspaceTabCountBadge count={approvalActionRequiredCount} />
          ) : null}
        </Link>
      ))}
    </nav>
  );
}

function ApprovalsWorkspaceTabCountBadge({ count }: { count: number }) {
  return (
    <span className="absolute -right-1 -top-1 grid h-5 min-w-5 place-items-center rounded-full bg-[#f51f59] px-1.5 text-[11px] font-extrabold leading-none text-white shadow-[0_0_0_2px_white]">
      {count}
    </span>
  );
}
