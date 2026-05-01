import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { Button } from "@keeya/ui";

import { useAuth } from "@/auth/auth-provider";
import { ArtifactCatalogHeader } from "@/components/workspace/artifact-catalog-header";
import {
  shouldShowTaskQueueSummaryCards,
  TaskQueueContent,
} from "@/components/workspace/task-queue-content";
import { useI18nFormatters, useLocale, useTranslations } from "@/i18n/i18n-provider";
import { getMessagesForLocale } from "@/i18n/messages";
import {
  startTaskInboxAutoRefresh,
  TASK_INBOX_PAGE_REFRESH_INTERVAL_MS,
} from "@/lib/task-inbox-auto-refresh";
import { fetchTaskInbox, type TaskInboxResponse, type TaskInboxSurface } from "@/lib/tasks-api";
import {
  buildTaskInboxRefreshPayload,
  dispatchTaskInboxRefresh,
  filterPendingInboxDisplayItems,
} from "@/lib/task-inbox-summary";
import {
  buildPendingInboxRows,
  buildPendingQueueSections,
  buildPendingSummaryCards,
} from "@/lib/task-inbox-view-model";

type TaskInboxPageProps = {
  containerClassName?: string;
  headerAfter?: ReactNode;
  homeHref?: string | null;
  surface: TaskInboxSurface;
};

type TaskInboxPageLoadState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ready"; snapshot: TaskInboxResponse };

export function TaskInboxPage({
  containerClassName = "space-y-4",
  headerAfter,
  homeHref = null,
  surface,
}: TaskInboxPageProps) {
  const { authContext } = useAuth();
  const locale = useLocale();
  const formatters = useI18nFormatters();
  const navigationT = useTranslations("navigation");
  const t = useTranslations("pending");
  const [loadState, setLoadState] = useState<TaskInboxPageLoadState>({ status: "loading" });
  const requestOptions = useMemo(
    () => ({
      surface,
    }),
    [surface],
  );

  useEffect(() => {
    let isMounted = true;

    // AI 编辑注释：这里把 Pending / Teams Tasks 共用的 inbox 读取逻辑收口到同一处，
    // 但 `surface` 继续由路由宿主显式传入。这样两个页面能复用同一套列表结构、
    // 分组和空态，同时避免 Teams 误拿 desktop surface 去请求后端。
    async function loadInbox() {
      try {
        const response = await fetchTaskInbox(requestOptions);
        if (isMounted) {
          setLoadState({ status: "ready", snapshot: response });
          // AI 编辑注释：Pending / Teams Tasks 页面拿到最新 inbox 后，要显式通知
          // WorkspaceShell 重新拉一次红点统计；否则壳层只保留旧值，就会出现
          // “页面里是 2 条，但左侧徽标还是 1”的错位。
          dispatchTaskInboxRefresh(buildTaskInboxRefreshPayload(response.items));
        }
      } catch (error) {
        if (isMounted) {
          // AI 编辑注释：首屏读取失败要进入显式错误态；但后台 polling
          // 偶发失败时保留上一份已渲染的服务端快照，避免用户正在处理 Pending
          // 队列时被一次网络抖动清空整页。下一轮 polling / focus 刷新会继续重试。
          setLoadState((current) => {
            if (current.status === "ready") {
              return current;
            }
            return {
              status: "error",
              message: error instanceof Error ? error.message : "",
            };
          });
        }
      }
    }

    void loadInbox();
    // AI 编辑注释：Pending / Teams Tasks 是任务系统的工作队列入口；
    // 当用户停留在页面上等待 OCR、审批或对账任务推进时，不能只依赖首屏读取。
    // 这里用共享 polling helper 在页面可见时定时重拉后端 Inbox read model，
    // 并在浏览器重新 focus / tab 重新可见时即时刷新一次。刷新结果仍然完全来自
    // `/tasks/inbox`，前端不凭计时器事件推断 task_state 或 action_state。
    const stopAutoRefresh = startTaskInboxAutoRefresh({
      intervalMs: TASK_INBOX_PAGE_REFRESH_INTERVAL_MS,
      onRefresh: loadInbox,
    });
    return () => {
      isMounted = false;
      stopAutoRefresh();
    };
  }, [requestOptions]);

  const actionableItems = useMemo(
    () => (loadState.status === "ready" ? filterPendingInboxDisplayItems(loadState.snapshot.items) : []),
    [loadState],
  );
  const rows = useMemo(
    () => buildPendingInboxRows(actionableItems, (value) => formatters.dueDate(value), surface),
    [actionableItems, formatters, surface],
  );
  const summaryCards = useMemo(
    () => buildPendingSummaryCards(rows, authContext?.actor.role ?? null),
    [authContext?.actor.role, rows],
  );
  const queueSections = useMemo(
    () => buildPendingQueueSections(rows, authContext?.actor.role ?? null),
    [authContext?.actor.role, rows],
  );
  const showSummaryCards = shouldShowTaskQueueSummaryCards(authContext?.actor.role ?? null);

  return (
    <div className={containerClassName}>
      <ArtifactCatalogHeader
        actions={
          homeHref ? (
            // AI 编辑注释：只有 desktop Pending 需要“回到 workspace 首页”的动作；
            // Teams 端没有同义的 workspace home 路由，因此由宿主决定是否注入这个按钮。
            <Button asChild variant="outline">
              <Link to={homeHref}>{navigationT("workspaceHome")}</Link>
            </Button>
          ) : undefined
        }
        title={t("page.title")}
      />
      {headerAfter ? headerAfter : null}

      <TaskQueueContent
        errorMessage={loadState.status === "error" ? loadState.message : ""}
        isError={loadState.status === "error"}
        isLoading={loadState.status === "loading"}
        queueSections={queueSections}
        rows={rows}
        showSummaryCards={showSummaryCards}
        summaryCards={summaryCards}
        t={t}
      />
    </div>
  );
}
