import { requestJson } from "@/lib/api-client";
import type { AuthSessionContext } from "@keeya/contracts";
import type { LocaleCode } from "@/i18n/locales";

export type TaskInboxSurface = "desktop" | "teams";
export type TaskInboxRefType = "job" | "notification" | "work_item";
export type TaskInboxActionState = "actionable" | "readonly" | "open_latest" | "expired" | "not_allowed";
export type TaskInboxBlockerSurface = "verifier" | "checker" | "storage" | "parser";
export type TaskInboxRecommendedAction = "retry_after_fix" | "mark_invalid" | "contact_admin";
export type TaskInboxOcrCandidateSource = "normalized_value";
export type TaskInboxOcrConfirmationStatus = "candidate" | "confirmed";
export type TaskInboxAssigneeScope = "assigned_to_me" | "role_queue";

export type TaskInboxOcrCandidateField = {
  key: string;
  label: string;
  source: TaskInboxOcrCandidateSource;
  value: string | number | boolean | null;
};

export type TaskInboxOcrCandidate = {
  confirmation_status: TaskInboxOcrConfirmationStatus;
  confirmed_fields_present: boolean;
  fields: TaskInboxOcrCandidateField[];
  reason_codes: string[];
  source: TaskInboxOcrCandidateSource;
};

// 这些字段逐一镜像后端 Task Inbox API 的 snake_case 响应，
// 前端不重新命名或裁剪权限字段，方便 contract test 直接发现后端契约漂移。
// `action_token` 必须保持可空但字段存在，由后端决定是否暴露真实 token。
export type TaskInboxItem = {
  action_expires_at: string | null;
  action_round: string | null;
  action_state: TaskInboxActionState;
  action_token: string | null;
  business_context: string | null;
  business_ref_id: string;
  business_ref_type: string;
  business_title: string | null;
  submitted_at: string | null;
  submitter_label: string | null;
  blocker_surface: TaskInboxBlockerSurface | null;
  deeplink_url: string | null;
  deadline_at: string | null;
  display_summary: string;
  is_latest_message: boolean;
  item_id: string;
  item_ref_type: TaskInboxRefType;
  job_id: string;
  job_state: string;
  job_type: string;
  job_version: number;
  latest_deeplink_url: string | null;
  latest_job_id: string | null;
  latest_message: string | null;
  latest_notification_id: string | null;
  message_status: string;
  message_version: number | null;
  next_action: string | null;
  ocr_candidate: TaskInboxOcrCandidate | null;
  reason_code: string | null;
  reason_message: string | null;
  recommended_action: TaskInboxRecommendedAction | null;
  requested_message_version: number | null;
  required_actor_ref: string | null;
  required_actor_role: string | null;
  source_file_id: string | null;
  stale_reason: string | null;
  verification_status: string;
  work_item_id: string | null;
  work_item_state: string | null;
};

export type TaskInboxResponse = {
  count: number;
  items: TaskInboxItem[];
  page: number | null;
  page_size: number | null;
  total: number;
};

export type ConfirmTaskInboxOcrCandidateResult = {
  accepted: boolean;
  job_id: string;
  message: string;
  status: string;
};

type TaskInboxDetailOptions = {
  messageVersion?: number;
  refType?: TaskInboxRefType;
  surface: TaskInboxSurface;
};

export type TaskInboxListOptions = {
  assigneeScope?: TaskInboxAssigneeScope | null;
  jobType?: string | null;
  page?: number;
  pageSize?: number;
  search?: string | null;
  surface: TaskInboxSurface;
};
const taskInboxListRequestDeduper = new Map<string, Promise<TaskInboxResponse>>();

function normalizeTaskInboxListOptions(input: TaskInboxSurface | TaskInboxListOptions): TaskInboxListOptions {
  if (typeof input === "string") {
    return { surface: input };
  }
  return input;
}

export function buildTaskInboxListPath(input: TaskInboxSurface | TaskInboxListOptions) {
  const options = normalizeTaskInboxListOptions(input);
  const params = new URLSearchParams({ surface: options.surface });
  // 中文注释：Pending 的分页与筛选必须直接对齐后端 `/tasks/inbox`
  // 查询参数；这样页面翻页、筛选、刷新都会回到同一份服务端真相，而不是在浏览器里继续裁剪全量列表。
  if (options.page !== undefined) {
    params.set("page", String(options.page));
  }
  if (options.pageSize !== undefined) {
    params.set("page_size", String(options.pageSize));
  }
  if (options.jobType) {
    params.set("job_type", options.jobType);
  }
  if (options.assigneeScope) {
    params.set("assignee_scope", options.assigneeScope);
  }
  if (options.search?.trim()) {
    params.set("search", options.search.trim());
  }
  return `/tasks/inbox?${params.toString()}`;
}

export function buildTaskInboxDetailPath(itemId: string, options: TaskInboxDetailOptions) {
  const params = new URLSearchParams({ surface: options.surface });
  if (options.refType) {
    params.set("ref_type", options.refType);
  }
  if (options.messageVersion !== undefined) {
    params.set("message_version", String(options.messageVersion));
  }
  return `/tasks/inbox/${encodeURIComponent(itemId)}?${params.toString()}`;
}

export async function fetchTaskInbox(input: TaskInboxSurface | TaskInboxListOptions): Promise<TaskInboxResponse> {
  // 中文注释：任务收件箱是桌面端与 Teams 共用的持久化真相源；
  // 这里强制固定走后端 Inbox API，不再保留任何历史临时适配分支。
  // 一旦后端不可用，调用方应该进入显式 error 状态，而不是静默显示旧的伪任务。
  const requestPath = buildTaskInboxListPath(input);
  const inFlightRequest = taskInboxListRequestDeduper.get(requestPath);
  if (inFlightRequest) {
    return inFlightRequest;
  }
  // AI 编辑注释：WorkspaceShell、Pending、Dashboard 在开发态 Strict Mode 下会出现
  // 同一时刻的重复 `/tasks/inbox` 拉取。这里按 query path 做 in-flight 去重，
  // 只合并“正在飞行中的同参请求”，请求结束立即清理，保证后续显式刷新仍会重新请求后端。
  const requestPromise = requestJson<TaskInboxResponse>(requestPath).finally(() => {
    taskInboxListRequestDeduper.delete(requestPath);
  });
  taskInboxListRequestDeduper.set(requestPath, requestPromise);
  return requestPromise;
}

export async function fetchTaskInboxItem(
  itemId: string,
  options: TaskInboxDetailOptions,
): Promise<TaskInboxItem> {
  return requestJson<TaskInboxItem>(buildTaskInboxDetailPath(itemId, options));
}

export async function confirmTaskInboxOcrCandidate(input: {
  authContext: AuthSessionContext;
  item: TaskInboxItem;
  locale: LocaleCode;
}): Promise<ConfirmTaskInboxOcrCandidateResult> {
  const { authContext, item, locale } = input;
  const messageVersion = readCurrentMessageVersion(item);

  if (!item.ocr_candidate || !item.source_file_id || !item.action_token || !item.action_expires_at || !messageVersion) {
    throw new Error("OCR confirmation action is not available for this task.");
  }

  // 中文注释：前端只把后端 Task Inbox 已投影的 normalized candidate 原样提交为
  // 用户确认输入；它不重算金额、不补造缺失字段，也不把 parsing notes/confidence
  // 这类解释信号写入 confirmed_fields。可信落库仍由后端 action token 与 OCR store guard 完成。
  return requestJson<ConfirmTaskInboxOcrCandidateResult>("/ocr/confirm-fields", {
    body: {
      action_expires_at: item.action_expires_at,
      action_token: item.action_token,
      actor_id: authContext.actor.id,
      channel: authContext.session.channel,
      company_id: authContext.company.id,
      confirmed_fields: buildConfirmedFieldsFromCandidate(item.ocr_candidate),
      job_id: item.job_id,
      job_version: item.job_version,
      locale,
      message_version: messageVersion,
      override_reason: "confirmed_from_task_detail",
      role: authContext.actor.role,
      source_file_id: item.source_file_id,
    },
    method: "POST",
  });
}

function readCurrentMessageVersion(item: TaskInboxItem) {
  if (item.message_version) {
    return item.message_version;
  }
  if (item.requested_message_version) {
    return item.requested_message_version;
  }
  const [, version] = item.action_round?.split(":") ?? [];
  return version ? Number(version) : null;
}

function buildConfirmedFieldsFromCandidate(candidate: TaskInboxOcrCandidate) {
  const excludedFields = new Set(["parsing_confidence", "ocr_confidence", "parsing_notes"]);
  return Object.fromEntries(
    candidate.fields
      .filter((field) => !excludedFields.has(field.key))
      .map((field) => [field.key, field.value]),
  );
}
