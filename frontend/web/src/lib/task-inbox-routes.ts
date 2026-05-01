import type { TaskInboxRefType, TaskInboxSurface } from "./task-inbox-types";

type TaskInboxDetailRouteOptions = {
  messageVersion?: number | null;
  refType?: TaskInboxRefType | null;
};

export function buildTaskInboxDetailRoute(
  taskId: string,
  surface: TaskInboxSurface,
  options: TaskInboxDetailRouteOptions = {},
) {
  // 中文注释：统一生成 Web 端当前生效的任务详情页地址，避免 Pending、Teams
  // 和旧 deeplink 兼容层各自手写路径后再次分叉。
  const basePath =
    surface === "teams"
      ? `/teams/tasks/${encodeURIComponent(taskId)}`
      : `/app/tasks/${encodeURIComponent(taskId)}`;
  const params = new URLSearchParams();

  if (options.refType) {
    params.set("ref_type", options.refType);
  }
  if (options.messageVersion !== undefined && options.messageVersion !== null) {
    params.set("message_version", String(options.messageVersion));
  }

  const query = params.toString();
  return query ? `${basePath}?${query}` : basePath;
}

export function buildLegacyDesktopTaskRedirect(taskId: string, searchParams: URLSearchParams) {
  // 中文注释：历史通知和 work item 里仍有 `/tasks/{job_id}` 形式的 deeplink。
  // 这里把旧入口统一重写到新的桌面详情页，并显式补上 `ref_type=job`，保证数据库中的
  // 旧链接无需批量回填也能继续打开。
  const nextParams = new URLSearchParams(searchParams);
  if (!nextParams.has("ref_type")) {
    nextParams.set("ref_type", "job");
  }
  const query = nextParams.toString();
  const encodedId = encodeURIComponent(taskId);
  return query ? `/app/tasks/${encodedId}?${query}` : `/app/tasks/${encodedId}`;
}

export function normalizeTaskInboxHref(href: string | null | undefined, surface: TaskInboxSurface) {
  if (!href) {
    return null;
  }

  // 中文注释：这里只兼容已知的旧 `/tasks/{job_id}` 形态；其他 `/app/...`、
  // `/teams/...` 业务链接保持原样，避免前端擅自改写后端已经裁决好的目标页面。
  const normalizedUrl = new URL(href, "https://keeya.local");
  const legacyTaskMatch = normalizedUrl.pathname.match(/^\/tasks\/([^/]+)$/);
  if (!legacyTaskMatch) {
    return href;
  }

  return buildTaskInboxDetailRoute(legacyTaskMatch[1], surface, {
    messageVersion: readTaskInboxMessageVersion(normalizedUrl.searchParams),
    refType: readTaskInboxRefType(normalizedUrl.searchParams.get("ref_type")) ?? "job",
  });
}

export function readTaskInboxRefType(value: string | null): TaskInboxRefType | undefined {
  if (value === "job" || value === "notification" || value === "work_item") {
    return value;
  }
  return undefined;
}

export function readTaskInboxMessageVersion(
  value: string | URLSearchParams | null,
): number | undefined {
  const rawValue =
    value instanceof URLSearchParams ? value.get("message_version") : value;
  if (!rawValue) {
    return undefined;
  }

  const parsed = Number(rawValue);
  return Number.isInteger(parsed) && parsed >= 0 ? parsed : undefined;
}
