export const TASK_INBOX_PAGE_REFRESH_INTERVAL_MS = 10_000;
export const TASK_INBOX_BADGE_REFRESH_INTERVAL_MS = 30_000;

type TaskInboxAutoRefreshWindow = {
  addEventListener(type: "focus", listener: EventListener): void;
  clearInterval(intervalId: ReturnType<typeof setInterval>): void;
  removeEventListener(type: "focus", listener: EventListener): void;
  setInterval(listener: () => void, intervalMs: number): ReturnType<typeof setInterval>;
};

type TaskInboxAutoRefreshDocument = {
  addEventListener(type: "visibilitychange", listener: EventListener): void;
  removeEventListener(type: "visibilitychange", listener: EventListener): void;
  visibilityState?: DocumentVisibilityState;
};

export type TaskInboxAutoRefreshOptions = {
  documentRef?: TaskInboxAutoRefreshDocument | null;
  intervalMs: number;
  onRefresh: () => Promise<void> | void;
  windowRef?: TaskInboxAutoRefreshWindow | null;
};

export function startTaskInboxAutoRefresh({
  documentRef = typeof document === "undefined" ? null : document,
  intervalMs,
  onRefresh,
  windowRef = typeof window === "undefined" ? null : window,
}: TaskInboxAutoRefreshOptions) {
  if (!windowRef || !documentRef) {
    return () => {};
  }

  const activeDocument = documentRef;
  const activeWindow = windowRef;
  let intervalId: ReturnType<typeof setInterval> | null = null;
  let isRefreshInFlight = false;
  let isStopped = false;

  // AI 编辑注释：Pending 列表和侧栏 badge 都必须以服务端 Task Inbox read model
  // 为真相源；这里的 polling 只负责“什么时候重新拉真相源”，不会缓存或合成
  // 业务状态。页面隐藏时暂停轮询，重新可见或重新 focus 时先即时刷新一次，
  // 避免用户切回工作台后继续看到旧的 actionable 待办数量。
  function refreshIfVisible() {
    if (isStopped || activeDocument.visibilityState === "hidden" || isRefreshInFlight) {
      return;
    }

    isRefreshInFlight = true;
    // AI 编辑注释：刷新函数多数情况下只是启动一次 fetch 并由调用方自己处理错误；
    // 这里仅用 in-flight 防止慢请求重叠。同步回调要立即释放锁；同步异常也只
    // 影响本轮刷新，不能让 focus/visibility 事件冒泡失败或让后续轮询永久停住。
    let refreshResult: Promise<void> | void;
    try {
      refreshResult = onRefresh();
    } catch {
      isRefreshInFlight = false;
      return;
    }
    if (!isPromiseLike(refreshResult)) {
      isRefreshInFlight = false;
      return;
    }
    // AI 编辑注释：异步刷新失败时由下一轮 polling / focus 重新尝试；
    // 自动刷新层不把错误升级成未处理 Promise，因为页面自己的首屏加载和手动动作
    // 已经负责展示错误态，这里只维护“继续重拉后端真相源”的节奏。
    void Promise.resolve(refreshResult)
      .catch(() => {})
      .finally(() => {
        isRefreshInFlight = false;
      });
  }

  function stopInterval() {
    if (intervalId === null) {
      return;
    }
    activeWindow.clearInterval(intervalId);
    intervalId = null;
  }

  function startInterval() {
    if (isStopped || activeDocument.visibilityState === "hidden" || intervalId !== null) {
      return;
    }
    intervalId = activeWindow.setInterval(refreshIfVisible, intervalMs);
  }

  function handleVisibilityChange() {
    if (activeDocument.visibilityState === "hidden") {
      stopInterval();
      return;
    }
    refreshIfVisible();
    startInterval();
  }

  function handleFocus() {
    refreshIfVisible();
    startInterval();
  }

  startInterval();
  activeDocument.addEventListener("visibilitychange", handleVisibilityChange);
  activeWindow.addEventListener("focus", handleFocus);

  return () => {
    isStopped = true;
    stopInterval();
    activeDocument.removeEventListener("visibilitychange", handleVisibilityChange);
    activeWindow.removeEventListener("focus", handleFocus);
  };
}

function isPromiseLike(value: Promise<void> | void): value is Promise<void> {
  return Boolean(value && typeof value.then === "function");
}
