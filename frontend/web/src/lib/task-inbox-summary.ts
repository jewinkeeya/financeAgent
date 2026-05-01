import type { TaskInboxItem } from "./task-inbox-types";

export const TASK_INBOX_REFRESH_EVENT = "keeya:task-inbox-refresh";

const openPendingActionStates = new Set<TaskInboxItem["action_state"]>(["actionable"]);

export type TaskInboxRefreshPayload = {
  displayCount: number;
  openCount: number;
};

export function filterPendingInboxDisplayItems(items: TaskInboxItem[]) {
  // 中文注释：Pending badge 与列表现在只统计“当前登录人可以推进”的有效动作。
  // 过期、只读、旧消息和无权限项目仍可通过详情页或异常入口回看，但不能继续
  // 出现在待办队列里，否则会把任务追踪记录误导成用户当前需要处理的工作。
  // 审批单已经由 Approvals 分支的 read model 承接；这里即使遇到旧后端或测试夹具
  // 投影出的 approval_ticket，也必须挡在 Pending 之外，避免同一审批对象重复计数。
  return items.filter((item) => item.action_state === "actionable" && !isApprovalTaskInboxItem(item));
}

export function countPendingInboxDisplayItems(items: TaskInboxItem[]) {
  // AI 编辑注释：侧栏 Pending 徽标要和 Pending 列表的可见行保持同一口径，
  // 因此这里先复用列表过滤规则，再统计 display item 数量，避免只读/过期
  // 任务继续污染待处理入口。
  return filterPendingInboxDisplayItems(items).length;
}

export function countOpenPendingInboxItems(items: TaskInboxItem[]) {
  return filterPendingInboxDisplayItems(items).filter((item) =>
    openPendingActionStates.has(item.action_state),
  ).length;
}

export function buildTaskInboxRefreshPayload(items: TaskInboxItem[]): TaskInboxRefreshPayload {
  return {
    displayCount: countPendingInboxDisplayItems(items),
    openCount: countOpenPendingInboxItems(items),
  };
}

export function readTaskInboxRefreshPayload(event: Event): TaskInboxRefreshPayload | null {
  if (!(event instanceof CustomEvent)) {
    return null;
  }
  const detail = event.detail;
  if (!detail || typeof detail !== "object") {
    return null;
  }
  const displayCount = Number((detail as Record<string, unknown>).displayCount);
  const openCount = Number((detail as Record<string, unknown>).openCount);
  if (!Number.isFinite(displayCount) || !Number.isFinite(openCount)) {
    return null;
  }
  return {
    displayCount: Math.max(0, Math.trunc(displayCount)),
    openCount: Math.max(0, Math.trunc(openCount)),
  };
}

export function dispatchTaskInboxRefresh(payload?: TaskInboxRefreshPayload) {
  // AI 编辑注释：旧行为是壳层收到刷新事件后再次请求 `/tasks/inbox`。
  // 现在允许页面在“已经拿到最新列表”时把统计值直接随事件带过去，
  // 这样 Pending/Dashboard 可以避免立刻触发一轮重复请求；如果调用方没有
  // 传 payload，壳层仍会按旧逻辑主动重拉，兼容详情页动作完成后的刷新语义。
  if (typeof window === "undefined") {
    return;
  }
  window.dispatchEvent(new CustomEvent(TASK_INBOX_REFRESH_EVENT, { detail: payload }));
}

function isApprovalTaskInboxItem(item: TaskInboxItem) {
  return item.job_type === "approval" || item.business_ref_type === "approval_ticket";
}
