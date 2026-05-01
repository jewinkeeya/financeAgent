"use client";

import { Link, useLocation } from "react-router-dom";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Icon, type IconifyIcon } from "@iconify/react/dist/offline";
import clipboardCheck from "@iconify-icons/lucide/clipboard-check";
import fileText from "@iconify-icons/lucide/file-text";
import receipt from "@iconify-icons/lucide/receipt";
import { Button, cn } from "@keeya/ui";

import { useAuth } from "@/auth/auth-provider";
import { WorkspaceCopilotPanel } from "@/components/copilot/workspace-copilot-panel";
import { WorkspaceAssistantArtifactContextProvider } from "@/components/workspace/workspace-assistant-artifact-context";
import { useTranslations } from "@/i18n/i18n-provider";
import {
  startTaskInboxAutoRefresh,
  TASK_INBOX_BADGE_REFRESH_INTERVAL_MS,
} from "@/lib/task-inbox-auto-refresh";
import {
  startApprovalEventsSocket,
  stopApprovalEventsSocket,
} from "@/lib/approval-events-socket";
import { fetchApprovalTickets } from "@/lib/approval-api";
import { fetchTaskInbox } from "@/lib/tasks-api";
import {
  countOpenPendingInboxItems,
  countPendingInboxDisplayItems,
  TASK_INBOX_REFRESH_EVENT,
} from "@/lib/task-inbox-summary";
import type { WorkspaceAssistantArtifactContext } from "@/lib/workspace-assistant-context";
import { buildWorkspaceNavigation, type WorkspaceNavGroup, type WorkspaceNavItem } from "@/lib/workspace-navigation";
import { toWebAuthContext } from "@/router/route-access";

type WorkspaceShellProps = {
  children: ReactNode;
};

export type WorkspaceAssistantContext = {
  actions: string[];
  intro: string;
  label: string;
};

export type WorkspaceAssistantSummary = {
  openWorkItems: number | null;
};

const sidebarStorageKey = "keeya-workspace-sidebar-collapsed";
// Keep the shell column classes literal so Tailwind can generate them at build
// time. Only the sidebar rail changes here; the content column stays untouched.
const shellGridClasses = {
  collapsedWithoutAssistant: "lg:grid-cols-[84px_minmax(0,1fr)]",
  collapsedWithAssistant: "lg:grid-cols-[84px_minmax(0,1fr)_420px]",
  expandedWithoutAssistant: "lg:grid-cols-[232px_minmax(0,1fr)]",
  expandedWithAssistant: "lg:grid-cols-[232px_minmax(0,1fr)_420px]",
} as const;

// AI 编辑注释：Dashboard 和列表根路由的核心任务都是扫描、比较和批量处理，
// 右侧聊天框会直接挤压财务看板、表格列、状态和卡片目录。这里用精确 pathname
// 只关闭这些宽画布页面，不用 startsWith，避免误伤详情页的上下文助手。
const assistantHiddenListRoutes = new Set([
  "/app/dashboard",
  "/app/approvals",
  "/app/artifacts/transactions",
  "/app/artifacts/reconciliation",
  "/app/artifacts/invoices",
  "/app/artifacts/reports",
]);

// AI 编辑注释：这些详情路由仍然保留 assistant rail，用于解释审批证据、交易分类、
// OCR 风险和报表 warning。公开版已经裁剪 forecast，详情前缀也必须同步删除，
// 否则旧链接会绕过模块裁剪继续获取上下文助手入口。
const assistantRetainedDetailRoutePrefixes = [
  "/app/approvals/",
  "/app/artifacts/transactions/",
  "/app/artifacts/invoices/",
  "/app/artifacts/reports/",
] as const;

export function WorkspaceShell({ children }: WorkspaceShellProps) {
  const { authContext } = useAuth();
  const tNavigation = useTranslations("navigation");
  const tAssistant = useTranslations("workspace.assistant");
  const { pathname, search } = useLocation();
  const showAssistant = shouldShowWorkspaceAssistant(pathname);
  // workspace shell 底部只保留 Settings 导航，避免与设置页内
  // 已经存在的统一退出入口重复。这样“退出”语义继续收口在 settings 页面，
  // 侧边栏则专注于工作区导航本身，不再额外挂一个并列的危险动作按钮。
  // 中文注释：侧边栏菜单不再只按静态信息架构渲染，而是复用 route guard 的
  // 最小权限切片。这样无财务权限用户进入 Dashboard 时，Artifacts 分组本身
  // 就不会出现，而不是等用户点击 Transactions / Invoices / Reports
  // 之后才被 no-permission 页面拦截。
  const navGroups = buildWorkspaceNavigation(
    tNavigation,
    authContext ? toWebAuthContext(authContext) : null,
  ) as WorkspaceNavGroup[];
  const context = getAssistantContext(pathname, tAssistant);
  const currentUserDisplayName =
    authContext?.user.name
    ?? authContext?.user.email
    ?? authContext?.company.name
    ?? authContext?.actor.id
    ?? "Keeya";
  const welcomeMessage = context.intro;
  const isMainChat = pathname === "/app/chat";
  const [approvalsWorkspaceItemCount, setApprovalsWorkspaceItemCount] = useState(0);
  const [isSidebarCollapsed, setIsSidebarCollapsed] = useState(false);
  const [isSidebarStateReady, setIsSidebarStateReady] = useState(false);
  const [openPendingItemCount, setOpenPendingItemCount] = useState<number | null>(null);
  // AI 编辑注释：右侧助手的页面上下文需要由具体详情页上报，shell 只保存当前
  // route 的只读 artifact 摘要并转交 CopilotKit；这里不从 URL 或聊天文本反推业务事实。
  const [assistantArtifactContext, setAssistantArtifactContext] =
    useState<WorkspaceAssistantArtifactContext | null>(null);

  useEffect(() => {
    try {
      const stored = window.localStorage.getItem(sidebarStorageKey);
      if (stored !== null) {
        setIsSidebarCollapsed(stored === "1");
      }
    } catch {
      // Ignore storage failures and keep the default expanded state.
    }

    setIsSidebarStateReady(true);
  }, []);

  useEffect(() => {
    if (!isSidebarStateReady) {
      return;
    }

    try {
      window.localStorage.setItem(sidebarStorageKey, isSidebarCollapsed ? "1" : "0");
    } catch {
      // Ignore storage failures and keep the current runtime state.
    }
  }, [isSidebarCollapsed, isSidebarStateReady]);

  useEffect(() => {
    // 审批实时通道跟随工作区登录态，而不是跟随某个详情页。
    // 这样切换列表/详情时只发 subscribe 消息，不会把 WebSocket 建连计入详情首屏。
    startApprovalEventsSocket(authContext?.session.id.raw ?? null);
    return () => {
      stopApprovalEventsSocket();
    };
  }, [authContext?.session.id.raw]);

  useEffect(() => {
    let isMounted = true;

    async function refreshApprovalsWorkspaceItemCount() {
      const [taskInboxResult, approvalActionRequiredResult] = await Promise.allSettled([
        fetchTaskInbox("desktop"),
        fetchApprovalTickets({ page: 1, pageSize: 1, scope: "action_required" }),
      ]);
      if (!isMounted) {
        return;
      }

      // AI 编辑注释：侧栏一级入口现在叫 Approvals，但它实际承接两个子分支：
      // Pending 的非审批任务队列，以及 Approvals 的 Needs my action 审批单。
      // Pending 已经不再补造 approval_ticket，所以这里必须分别读取两个 canonical
      // read model 后求和，避免左侧 badge 只显示 Pending、漏掉待我审批的审批单。
      const taskInboxItems = taskInboxResult.status === "fulfilled" ? taskInboxResult.value.items : [];
      const nextDisplayCount = countPendingInboxDisplayItems(taskInboxItems);
      const nextOpenCount = countOpenPendingInboxItems(taskInboxItems);
      const nextApprovalActionRequiredCount =
        approvalActionRequiredResult.status === "fulfilled" ? approvalActionRequiredResult.value.total : 0;
      setApprovalsWorkspaceItemCount(nextDisplayCount + nextApprovalActionRequiredCount);
      // Copilot 上下文仍保留 Pending runtime 自己的 open/actionable 口径，
      // 避免助手把审批 read model 里的待处理单误解释成 task runtime work item。
      setOpenPendingItemCount(nextOpenCount);
    }

    // 中文注释：侧栏红点必须来自真实 Pending / Approvals read model，而不是静态
    // workspace demo summary；但这里不再跟着 `pathname` 每次切路由都重查。
    // 否则进入 Pending 或 Approvals 时会和页面自己的列表请求并发打后端，等于把首屏压力翻倍。
    // 现在改成“壳层初始化一次 + 详情页/动作完成后显式广播刷新事件”，
    // 保持 badge 真相源不变，同时收掉不必要的重复查询。
    void refreshApprovalsWorkspaceItemCount();
    // AI 编辑注释：侧栏 badge 是用户在任意工作区发现 Pending 新待办或待审批单的入口。
    // 它不需要像列表页一样高频刷新，但必须在用户停留在 Dashboard、Chat 或
    // Artifacts 时周期性回读真实 read model；隐藏 tab 暂停、重新可见/focus 即时刷新，
    // 避免后台任务已经产生 actionable 待办而导航数字仍长时间停在旧值。
    const stopAutoRefresh = startTaskInboxAutoRefresh({
      intervalMs: TASK_INBOX_BADGE_REFRESH_INTERVAL_MS,
      onRefresh: refreshApprovalsWorkspaceItemCount,
    });
    window.addEventListener(TASK_INBOX_REFRESH_EVENT, refreshApprovalsWorkspaceItemCount);
    return () => {
      isMounted = false;
      stopAutoRefresh();
      window.removeEventListener(TASK_INBOX_REFRESH_EVENT, refreshApprovalsWorkspaceItemCount);
    };
  }, [authContext?.actor.id, authContext?.company.id]);

  const gridClass = cn(
    "grid min-h-screen transition-[grid-template-columns] duration-300 ease-out",
    showAssistant
      ? isSidebarCollapsed
        ? shellGridClasses.collapsedWithAssistant
        : shellGridClasses.expandedWithAssistant
      : isSidebarCollapsed
        ? shellGridClasses.collapsedWithoutAssistant
        : shellGridClasses.expandedWithoutAssistant,
  );
  const sidebarLabel = isSidebarCollapsed ? tNavigation("expandSidebar") : tNavigation("collapseSidebar");
  const assistantSummary: WorkspaceAssistantSummary = {
    openWorkItems: openPendingItemCount,
  };
  // AI 编辑注释：Provider value 需要保持稳定引用，否则子详情页的 effect 会在
  // shell 每次刷新 badge 或折叠状态时重复发布同一份 artifact context。
  const assistantArtifactContextController = useMemo(
    () => ({
      artifactContext: assistantArtifactContext,
      setArtifactContext: setAssistantArtifactContext,
    }),
    [assistantArtifactContext],
  );
  return (
    <main className="min-h-screen text-[color:var(--ink)]">
      <WorkspaceAssistantArtifactContextProvider value={assistantArtifactContextController}>
        <div className={gridClass}>
          <aside
            id="workspace-sidebar"
            className={cn(
              "border-b border-[#e5eaf2] bg-white lg:sticky lg:top-0 lg:h-screen lg:border-b-0 lg:border-r",
              isSidebarCollapsed && "lg:overflow-hidden",
            )}
          >
          <div
            className={cn(
              "flex h-full flex-col px-4 py-4 transition-all duration-300",
              isSidebarCollapsed && "lg:px-3 lg:py-3",
            )}
          >
            <div className={cn("flex items-center gap-3", isSidebarCollapsed ? "justify-center" : "justify-between")}>
              {!isSidebarCollapsed ? (
                <Link
                  aria-label={tNavigation("workspaceHome")}
                  className="flex min-w-0 items-center gap-3"
                  to="/app/chat"
                  title={tNavigation("workspaceHome")}
                >
                  <span className="grid h-10 w-10 place-items-center rounded-[8px] bg-[color:var(--brand-end)] text-[18px] font-extrabold text-white shadow-[0_12px_30px_rgba(47,124,246,0.28)]">
                    K
                  </span>
                  <span className="text-[17px] font-extrabold tracking-[-0.02em] text-[#111827]">Keeya</span>
                </Link>
              ) : null}
              <Button
                aria-label={sidebarLabel}
                aria-controls="workspace-sidebar"
                aria-expanded={!isSidebarCollapsed}
                className={cn(
                  "!h-9 !min-h-9 !w-9 !px-0 !rounded-[8px] text-[#667085] shadow-[0_8px_24px_rgba(56,86,151,0.08)]",
                  isSidebarCollapsed && "lg:mx-auto",
                )}
                onClick={() => setIsSidebarCollapsed((current) => !current)}
                title={sidebarLabel}
                variant="outline"
                size="sm"
                type="button"
              >
                <SidebarToggleIcon collapsed={isSidebarCollapsed} />
                <span className="sr-only">{sidebarLabel}</span>
              </Button>
            </div>

            <nav className={cn("mt-4 flex flex-1 flex-col gap-2.5", isSidebarCollapsed && "lg:mt-5 lg:gap-2")}>
              {navGroups.map((group, groupIndex) => (
                <div
                  className={cn(
                    "grid gap-2",
                    group.label ? "border-t border-[#e5eaf2] pt-4" : "",
                    group.pushToBottom ? "mt-auto border-t border-[#e5eaf2] pt-4" : "",
                    isSidebarCollapsed && "lg:gap-2 lg:pt-4",
                  )}
                  key={group.label ?? groupIndex}
                >
                  {group.label ? (
                    <p
                      className={cn(
                        "text-[10px] font-extrabold uppercase tracking-[0.24em] text-[#9aa8c6]",
                        isSidebarCollapsed && "lg:hidden",
                      )}
                    >
                      {group.label}
                    </p>
                  ) : null}
                  {group.items.map((item) => {
                    const active = isActiveNav({ pathname, search }, item);

                    return (
                      <Link
                        className={cn(
                          // AI 编辑注释：左侧一级导航在展开态承担主信息架构入口，
                          // 因此这里把字号从 14px 提升到 16px，增强可读性与扫读效率。
                          // 同时继续复用既有圆角、间距与 active/hover 视觉，避免仅因字体放大
                          // 就破坏工作台侧栏与主内容区之间已经稳定的层级关系。
                          "relative flex min-h-[46px] items-center gap-3 rounded-[8px] px-4 text-[16px] font-semibold tracking-[-0.01em] text-[#526071] transition",
                          isSidebarCollapsed ? "lg:mx-auto lg:h-12 lg:w-12 lg:justify-center lg:px-0" : "justify-between",
                          active
                            ? "border border-[#dfe6ef] bg-white text-[#111827] shadow-sm"
                            : "hover:bg-[#f8fafc] hover:text-[#111827]",
                        )}
                        aria-label={item.label}
                        to={item.href}
                        key={item.href}
                        title={item.label}
                      >
                        <span className={cn("flex items-center gap-3", isSidebarCollapsed && "lg:gap-0")}>
                          <NavIcon active={active} collapsed={isSidebarCollapsed} name={item.icon} tone={item.tone} />
                          <span className={cn(isSidebarCollapsed && "lg:sr-only")}>{item.label}</span>
                        </span>
                        {item.count && approvalsWorkspaceItemCount > 0 ? (
                          <PendingBadge count={approvalsWorkspaceItemCount} collapsed={isSidebarCollapsed} />
                        ) : null}
                      </Link>
                    );
                  })}
                </div>
              ))}
            </nav>
          </div>
          </aside>

          <section className={cn("min-w-0", isMainChat && "h-screen overflow-hidden")}>
          <div
            className={
              // AI 编辑注释：工作区主内容的四周留白统一收敛为“手机 16px、Pad/桌面 20px”。
              // 这样可以同时解决桌面端标题上方、侧栏右侧、页面底部留白过大的问题，
              // 也避免在手机上继续套用桌面级大 padding，导致有效内容宽度被过度吃掉。
              isMainChat
                ? "flex h-full min-h-0 flex-col px-4 pt-4 pb-4 md:px-5 md:pt-5 md:pb-5"
                : "px-4 py-4 md:px-5 md:py-5"
            }
          >
            {children}
          </div>
          </section>

          {showAssistant ? (
            <WorkspaceCopilotPanel
              currentArtifact={assistantArtifactContext}
              context={context}
              currentUserDisplayName={currentUserDisplayName}
              pathname={pathname}
              summary={assistantSummary}
              welcomeMessage={welcomeMessage}
            />
          ) : null}
        </div>
      </WorkspaceAssistantArtifactContextProvider>
    </main>
  );
}

type IconName = "approval" | "chat" | "clock" | "dashboard" | "document" | "pie" | "receipt" | "reconcile" | "settings" | "trend";

const iconToneClass = {
  blue: "text-[#2f7cf6]",
  green: "text-[#14b86a]",
  orange: "text-[#ff6b1a]",
  purple: "text-[#b653f2]",
};

// AI 编辑注释：这里只登记这次用户明确点名需要替换的三个侧栏图标。
// `Lucide` 各 glyph 共用 24x24 viewBox，能把 `Approvals / Transactions / Invoices`
// 的外框尺寸、内容留白和视觉中心统一起来；其余导航项继续保留当前手写 SVG，
// 避免一次小修正顺带引入整组导航语义变化或视觉漂移。
const workspaceNavIconNames = {
  approval: "lucide:clipboard-check",
  document: "lucide:file-text",
  receipt: "lucide:receipt",
} as const;

type WorkspaceNavGlyphName = keyof typeof workspaceNavIconNames;

const workspaceNavIconMap: Record<WorkspaceNavGlyphName, IconifyIcon> = {
  approval: clipboardCheck,
  document: fileText,
  receipt,
};

function NavIcon({
  active,
  collapsed,
  name,
  tone,
}: {
  active: boolean;
  collapsed: boolean;
  name: IconName;
  tone?: "blue" | "green" | "orange" | "purple";
}) {
  // AI 编辑注释：折叠态侧栏隐藏文字后，图标会变成用户识别导航语义的唯一视觉锚点，
  // 因此这里在折叠态将图标维持在 24px，保证点击目标和识别效率。
  // 展开态则继续上提到 20px，并把笔画略微加粗：线框图标在同尺寸下
  // 视觉重量天然比文字更轻，只放大盒子仍可能显得偏小，所以这里同时补一点笔画厚度，
  // 让它在视觉上至少能和 16px 的导航文案持平。
  //
  // AI 编辑注释：用户这次只点名了 Approvals / Transactions / Invoices 三个图标
  // “宽高不一致、观感不好”，所以这里仅把这三项切到 Lucide 的统一 24x24 glyph 盒子。
  // 这样既能让三个图标的外轮廓、留白和视觉重心对齐，又不会波及其他导航图标的既有风格，
  // 保持这次改动严格收敛在用户指定范围内。
  const className = cn(
    collapsed ? "h-6 w-6 shrink-0" : "h-5 w-5 shrink-0",
    active ? "text-[#111827]" : tone ? iconToneClass[tone] : "text-[#9aa8c6]",
  );
  const iconSize = collapsed ? 24 : 20;
  const iconifyGlyph = workspaceNavIconMap[name as WorkspaceNavGlyphName];

  if (iconifyGlyph) {
    return (
      <Icon
        aria-hidden="true"
        className={className}
        height={iconSize}
        icon={iconifyGlyph}
        ssr={true}
        width={iconSize}
      />
    );
  }

  const common = {
    className,
    fill: "none",
    stroke: "currentColor",
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
    strokeWidth: collapsed ? 2 : 2.2,
  };

  switch (name) {
    case "chat":
      return (
        <svg {...common} viewBox="0 0 24 24">
          <path d="M4 5.5h16v11H8.5L4 20V5.5Z" />
        </svg>
      );
    case "dashboard":
      return (
        <svg {...common} viewBox="0 0 24 24">
          <path d="M4 19V9" />
          <path d="M10 19V5" />
          <path d="M16 19v-7" />
          <path d="M20 19H3" />
        </svg>
      );
    case "clock":
      return (
        <svg {...common} viewBox="0 0 24 24">
          <circle cx="12" cy="12" r="9" />
          <path d="M12 7v5l3 2" />
        </svg>
      );
    case "reconcile":
      return (
        <svg {...common} viewBox="0 0 24 24">
          <path d="M7 7h10" />
          <path d="M14 4l3 3-3 3" />
          <path d="M17 17H7" />
          <path d="M10 14l-3 3 3 3" />
        </svg>
      );
    case "pie":
      return (
        <svg {...common} viewBox="0 0 24 24">
          <path d="M12 3v9h9" />
          <path d="M19.5 15A8 8 0 1 1 9 4.5" />
        </svg>
      );
    case "trend":
      return (
        <svg {...common} viewBox="0 0 24 24">
          <path d="M4 19h16" />
          <path d="M5 16l5-5 4 3 5-7" />
        </svg>
      );
    case "settings":
      return (
        <svg {...common} viewBox="0 0 24 24">
          <circle cx="12" cy="12" r="3" />
          <path d="M19 12a7 7 0 0 0-.1-1.2l2-1.5-2-3.4-2.4 1a7 7 0 0 0-2-1.2L14 3h-4l-.5 2.7a7 7 0 0 0-2 1.2l-2.4-1-2 3.4 2 1.5A7 7 0 0 0 5 12c0 .4 0 .8.1 1.2l-2 1.5 2 3.4 2.4-1a7 7 0 0 0 2 1.2L10 21h4l.5-2.7a7 7 0 0 0 2-1.2l2.4 1 2-3.4-2-1.5c.1-.4.1-.8.1-1.2Z" />
        </svg>
      );
  }
}

function SidebarToggleIcon({ collapsed }: { collapsed: boolean }) {
  return (
    <svg aria-hidden="true" className="h-4 w-4" fill="none" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" viewBox="0 0 24 24">
      {collapsed ? (
        <>
          <path d="M10 6l-6 6 6 6" />
          <path d="M20 12H4" />
        </>
      ) : (
        <>
          <path d="M14 6l6 6-6 6" />
          <path d="M4 12h16" />
        </>
      )}
    </svg>
  );
}

function PendingBadge({ collapsed, count }: { collapsed: boolean; count: number | null }) {
  if (!count) {
    return null;
  }

  if (collapsed) {
    return (
      <span
        aria-hidden="true"
        className="absolute right-1 top-1 h-3 w-3 rounded-full bg-[#f51f59] shadow-[0_0_0_2px_white]"
      />
    );
  }

  return <span className="grid h-5 min-w-5 place-items-center rounded-full bg-[#f51f59] px-1.5 text-[11px] font-extrabold leading-none text-white">{count}</span>;
}

function buildAssistantContext(
  t: ReturnType<typeof useTranslations>,
  key: "approval" | "dashboard" | "invoices" | "pending" | "reports" | "transactions",
): WorkspaceAssistantContext {
  // Shell 的 assistant 文案和导航一样属于全局 UI chrome，统一从 catalog
  // 读取后，后续新增 workspace 入口不会再复制一套英文说明。
  return {
    actions: [t(`${key}.actionOne`), t(`${key}.actionTwo`), t(`${key}.actionThree`)],
    intro: t(`${key}.intro`),
    label: t(`${key}.label`),
  };
}

function shouldShowWorkspaceAssistant(pathname: string) {
  // AI 编辑注释：Main Chat 是主对话区，Settings 是配置表单页，而 Pending 和
  // 业务对象列表页都是高密度处理/浏览画布。这些页面关闭右侧助手，把空间还给主内容；
  // 进入具体对象详情后再打开上下文助手，承接解释、追问和辅助动作。
  const isHiddenListRoute = assistantHiddenListRoutes.has(pathname);
  const isRetainedDetailRoute = assistantRetainedDetailRoutePrefixes.some((prefix) => pathname.startsWith(prefix));

  if (pathname === "/app/chat" || pathname === "/app/pending" || pathname.startsWith("/app/settings")) {
    return false;
  }

  if (isHiddenListRoute && !isRetainedDetailRoute) {
    return false;
  }

  return true;
}

function getAssistantContext(pathname: string, t: ReturnType<typeof useTranslations>) {
  if (pathname.startsWith("/app/approvals")) {
    return buildAssistantContext(t, "approval");
  }

  if (pathname === "/app/pending") {
    return buildAssistantContext(t, "pending");
  }

  if (pathname.startsWith("/app/artifacts/transactions")) {
    return buildAssistantContext(t, "transactions");
  }

  if (pathname.startsWith("/app/artifacts/reconciliation")) {
    return buildAssistantContext(t, "transactions");
  }

  if (pathname.startsWith("/app/artifacts/invoices")) {
    return buildAssistantContext(t, "invoices");
  }

  if (pathname.startsWith("/app/artifacts/reports")) {
    return buildAssistantContext(t, "reports");
  }

  return buildAssistantContext(t, "dashboard");
}

function isActiveNav(
  location: {
    pathname: string;
    search: string;
  },
  item: WorkspaceNavItem,
) {
  const [hrefPath, hrefSearch = ""] = item.href.split("?");

  if (hrefSearch) {
    // AI 编辑注释：筛选型导航仍可能携带 query；active 判断必须同时匹配查询参数，
    // 避免两个共享路径的入口在同一页面同时高亮。
    if (location.pathname !== hrefPath) {
      return false;
    }

    const expectedParams = new URLSearchParams(hrefSearch);
    const currentParams = new URLSearchParams(location.search);
    for (const [key, value] of expectedParams) {
      if (currentParams.get(key) !== value) {
        return false;
      }
    }
    return true;
  }

  if (hrefPath === "/app/dashboard") {
    return location.pathname === hrefPath;
  }

  if (hrefPath === "/app/settings/company") {
    return location.pathname.startsWith("/app/settings");
  }

  if (hrefPath === "/app/pending" && location.pathname.startsWith("/app/approvals")) {
    // AI 编辑注释：Pending 已经收进侧栏 Approvals 入口的页内标签。
    // 侧栏默认 href 指向 Pending，但用户切到 Approvals 子视图或审批详情时，
    // 侧栏 active 态仍必须跟随合并后的一级入口。
    return true;
  }

  return location.pathname === hrefPath || location.pathname.startsWith(`${hrefPath}/`);
}
