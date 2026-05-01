import type { InvoiceCheckerReasonMessages } from "@/i18n/messages/invoice-checker-reason";
import { buildTaskInboxPendingReasonText } from "@/lib/task-inbox-pending-reason";

import { buildTaskInboxDetailRoute, normalizeTaskInboxHref } from "./task-inbox-routes";
import { filterPendingInboxDisplayItems } from "./task-inbox-summary";
import type { TaskInboxItem, TaskInboxSurface } from "./task-inbox-types";

type BadgeTone = "default" | "success" | "warning" | "destructive";

export type PendingInboxRow = {
  actionLabelKey: string;
  assigneeLabel: string;
  badgeTone: BadgeTone;
  description: string;
  href: string;
  id: string;
  objectLabel: string;
  objectTypeLabel: string;
  priorityKey: "priority.high" | "priority.medium" | "priority.low";
  statusKey: string;
  typeLabel: string;
};

export type PendingSummaryCard = {
  count: number;
  descriptionKey: string;
  id: string;
  labelKey: string;
};

export type PendingQueueSection = {
  descriptionKey: string;
  id: string;
  rows: PendingInboxRow[];
  titleKey: string;
};

export type TeamsInboxRow = {
  code: string;
  detail: string;
  href: string;
  meta: string;
  statusKey: string;
  statusTone: BadgeTone;
};

export type TeamsInboxSection = {
  descriptionKey: string;
  id: "completed" | "needsAction" | "tracking";
  rows: TeamsInboxRow[];
  titleKey: string;
};

export type TeamsInboxDetail = {
  actionLabelKey: string;
  badgeTone: BadgeTone;
  detailRows: Array<{ labelKey: string; value: string }>;
  guidanceKey: string;
  href: string;
  statusKey: string;
  title: string;
};

export type DesktopInboxDetail = {
  actionLabelKey: string;
  badgeTone: BadgeTone;
  detailRows: Array<{ labelKey: string; value: string }>;
  guidanceKey: string;
  href: string;
  ocrCandidate: DesktopOcrCandidateDetail | null;
  overviewRows: Array<{ labelKey: string; value: string }>;
  pendingFacts: Array<{ labelKey: string; value: string }>;
  pendingReason: string;
  statusKey: string;
  trackingRows: Array<{ labelKey: string; value: string }>;
  title: string;
  titleKey?: string;
};

export type DesktopOcrCandidateDetail = {
  confirmationStatusKey: string;
  fieldStatusKey: string;
  fields: Array<{ key: string; label: string; statusKey: string; value: string }>;
  hintKey: string;
  reasonBadges: Array<{ code: string; labelKey: string }>;
  reasonCodes: string[];
  sectionTitleKey: string;
  sourceKey: string;
  titleKey: string;
};

export function buildPendingInboxRows(
  items: TaskInboxItem[],
  _formatDueDate: (value: string) => string,
  surface: TaskInboxSurface = "desktop",
  invoiceCheckerReasonMessages?: InvoiceCheckerReasonMessages,
): PendingInboxRow[] {
  // 中文注释：Pending 首页列表不再承担“截止时间”展示职责。
  // 这里继续只消费后端的业务标题、原始提交目的和提交人信息，避免前端
  // 把 invoice_date / updated_at 之类并不可信的字段包装成用户可见的 Due。
  return filterPendingInboxDisplayItems(items).map((item) => ({
    actionLabelKey: item.action_state === "open_latest" ? "openLatest" : "open",
    assigneeLabel: readPendingAssigneeLabel(item),
    badgeTone: getTaskInboxBadgeTone(item),
    description: buildPendingDescription(item, invoiceCheckerReasonMessages),
    // AI 编辑注释：Pending 队列表格现在同时被 desktop Pending 和 Teams Tasks 复用。
    // 跳转 surface 必须跟随当前宿主生成，避免 Teams 页面沿用 desktop fallback 路径，
    // 点开以后跳出 iframe 或落到错误详情页。
    href: buildTaskInboxHref(item, surface),
    id: item.item_id,
    objectLabel: item.business_title ?? item.business_ref_id,
    objectTypeLabel: displayEnum(item.business_ref_type),
    priorityKey: readPendingPriorityKey(item),
    statusKey: getTaskInboxStatusKey(item),
    typeLabel: displayEnum(item.next_action ?? item.job_type),
  }));
}

export function buildPendingSummaryCards(
  _rows: PendingInboxRow[],
  _viewerRole: string | null,
  _now: Date = new Date(),
): PendingSummaryCard[] {
  // AI 编辑注释：Pending 与 Approvals 已经拆成同一入口下的两个分支。
  // 待审批数量应来自 Approvals read model；Pending 内部不再构建
  // Total / Approval / Other 这类会重复表达审批单的 summary 卡片。
  return [];
}

export function buildPendingQueueSections(
  rows: PendingInboxRow[],
  _viewerRole: string | null,
): PendingQueueSection[] {
  // AI 编辑注释：Pending 现在只承接非审批任务队列，因此不再按审批角色
  // 拆分“Approvals / Other”。审批单统一走 `/app/approvals` 列表和详情。
  return [
    {
      descriptionKey: "sections.all.description",
      id: "all",
      rows,
      titleKey: "sections.all.title",
    },
  ];
}

export function buildTeamsInboxRows(
  items: TaskInboxItem[],
  formatDueDate: (value: string) => string,
): TeamsInboxRow[] {
  return items.map((item) => buildTeamsInboxRow(item, formatDueDate));
}

export function buildTeamsInboxSections(
  items: TaskInboxItem[],
  formatDueDate: (value: string) => string,
): TeamsInboxSection[] {
  const rowsBySection: Record<TeamsInboxSection["id"], TeamsInboxRow[]> = {
    completed: [],
    needsAction: [],
    tracking: [],
  };

  for (const item of items) {
    // AI 编辑注释：Teams My Tasks 的页面语义是“当前可操作 + 跟踪中 + 最近完成”。
    // 这里按后端已经投影好的 `job_state` / `action_state` 分段：
    // 1. `actionable` 留在 Needs Action；
    // 2. `succeeded` 进入 Completed；
    // 3. 其余仍可见的 tracking 项统一进入 In Progress。
    // 页面层只消费 section 结果，不再自己重写状态机判断。
    rowsBySection[readTeamsInboxSectionId(item)].push(buildTeamsInboxRow(item, formatDueDate));
  }

  const sections: TeamsInboxSection[] = [
    {
      descriptionKey: "sections.needsAction.description",
      id: "needsAction",
      rows: rowsBySection.needsAction,
      titleKey: "sections.needsAction.title",
    },
    {
      descriptionKey: "sections.tracking.description",
      id: "tracking",
      rows: rowsBySection.tracking,
      titleKey: "sections.tracking.title",
    },
    {
      descriptionKey: "sections.completed.description",
      id: "completed",
      rows: rowsBySection.completed,
      titleKey: "sections.completed.title",
    },
  ];

  return sections.filter((section) => section.rows.length > 0);
}

export function buildTeamsInboxDetail(
  item: TaskInboxItem,
  formatDueDate: (value: string) => string,
): TeamsInboxDetail {
  return {
    actionLabelKey: item.action_state === "open_latest" ? "openLatest" : "openTask",
    badgeTone: getTeamsTaskInboxBadgeTone(item),
    detailRows: [
      { labelKey: "fields.status", value: displayEnum(item.job_state) },
      { labelKey: "fields.object", value: `${item.business_ref_type} - ${item.business_ref_id}` },
      { labelKey: "fields.nextAction", value: displayEnum(item.next_action ?? item.action_state) },
      { labelKey: "fields.latestUpdate", value: item.display_summary },
      { labelKey: "fields.due", value: item.deadline_at ? formatDueDate(item.deadline_at) : "" },
      { labelKey: "fields.job", value: item.job_id },
      { labelKey: "fields.verification", value: item.verification_status },
      { labelKey: "fields.actionState", value: displayEnum(item.action_state) },
    ].filter((row) => row.value !== ""),
    guidanceKey: getTeamsTaskInboxGuidanceKey(item),
    href: buildTaskInboxHref(item, "teams"),
    statusKey: getTeamsTaskInboxStatusKey(item),
    title: item.latest_message ?? item.display_summary,
  };
}

export function buildDesktopInboxDetail(
  item: TaskInboxItem,
  formatDueDate: (value: string) => string,
): DesktopInboxDetail {
  const ocrCandidate = buildDesktopOcrCandidateDetail(item);
  const overviewRows = [
    { labelKey: "fields.object", value: `${item.business_ref_type} - ${item.business_ref_id}` },
    { labelKey: "fields.nextAction", value: displayEnum(item.next_action ?? item.action_state) },
    { labelKey: "fields.due", value: item.deadline_at ? formatDueDate(item.deadline_at) : "" },
  ].filter((row) => row.value !== "");
  const pendingFacts = [
    { labelKey: "fields.latestUpdate", value: item.latest_message ?? item.display_summary },
    { labelKey: "fields.verification", value: item.verification_status },
  ].filter((row) => row.value !== "");
  const trackingRows = [
    { labelKey: "fields.status", value: displayEnum(item.job_state) },
    { labelKey: "fields.job", value: item.job_id },
    { labelKey: "fields.actionState", value: displayEnum(item.action_state) },
  ].filter((row) => row.value !== "");
  const detailRows = [
    ...overviewRows,
    ...pendingFacts,
    ...trackingRows,
  ];
  return {
    actionLabelKey: getDesktopTaskActionLabelKey(item),
    badgeTone: getTaskInboxBadgeTone(item),
    detailRows,
    guidanceKey: getDesktopTaskInboxGuidanceKey(item),
    href: buildTaskInboxHref(item, "desktop"),
    ocrCandidate,
    overviewRows,
    pendingFacts,
    pendingReason: item.display_summary,
    statusKey: getTaskInboxStatusKey(item),
    trackingRows,
    title: item.latest_message ?? item.display_summary,
    titleKey: ocrCandidate?.titleKey,
  };
}

export function buildTaskInboxHref(item: TaskInboxItem, surface: TaskInboxSurface) {
  // 跳转目标优先使用后端给出的 latest_deeplink_url；当旧消息已
  // stale/superseded 时，后端会把它指向最新可见任务或清空不可用 desktop 链接。
  // 前端只做两类兼容：
  // 1. 把历史 `/tasks/{job_id}` deeplink 规范化到当前详情页；
  // 2. 当后端未提供 deeplink 时，回退到当前 surface 的任务详情页，
  //    这样 Pending 至少还能先打开状态详情，而不是回到列表原地报错。
  const fallback =
    surface === "teams"
      ? buildTaskInboxDetailRoute(item.item_id, "teams", {
          messageVersion: item.message_version,
          refType: item.item_ref_type,
        })
      : buildTaskInboxDetailRoute(item.job_id, "desktop", { refType: "job" });
  return (
    normalizeTaskInboxHref(item.latest_deeplink_url, surface) ??
    normalizeTaskInboxHref(item.deeplink_url, surface) ??
    fallback
  );
}

export function getTaskInboxStatusKey(item: TaskInboxItem) {
  // action_state 是后端权限、channel、action round 和 token 校验后的
  // 最终状态；这里仅映射文案 key，不能把 readonly/not_allowed 再升级成可操作。
  switch (item.action_state) {
    case "actionable":
      return "status.actionable";
    case "open_latest":
      return "status.openLatest";
    case "expired":
      return "status.expired";
    case "not_allowed":
      return "status.notAllowed";
    case "readonly":
      return "status.readonly";
  }
}

function getTaskInboxGuidanceKey(item: TaskInboxItem) {
  switch (item.action_state) {
    case "actionable":
      return "guidance.actionable";
    case "open_latest":
      return "guidance.openLatest";
    case "expired":
      return "guidance.expired";
    case "not_allowed":
      return "guidance.notAllowed";
    case "readonly":
      return "guidance.readonly";
  }
}

function getDesktopTaskInboxGuidanceKey(item: TaskInboxItem) {
  switch (item.action_state) {
    case "actionable":
      return "guidance.actionable";
    case "open_latest":
      return "guidance.openLatest";
    case "expired":
      return "guidance.expired";
    case "not_allowed":
      return "guidance.notAllowed";
    case "readonly":
      return "guidance.readonly";
  }
}

function getDesktopTaskActionLabelKey(item: TaskInboxItem) {
  if (
    item.action_state === "actionable" &&
    item.next_action === "confirm_fields" &&
    item.ocr_candidate?.confirmation_status === "candidate"
  ) {
    return "confirmFields";
  }
  return item.action_state === "open_latest" ? "openLatest" : "open";
}

function getTaskInboxBadgeTone(item: TaskInboxItem): BadgeTone {
  switch (item.action_state) {
    case "actionable":
      return "warning";
    case "open_latest":
      return "success";
    case "expired":
      return "destructive";
    case "not_allowed":
    case "readonly":
      return "default";
  }
}

function buildPendingDescription(
  item: TaskInboxItem,
  invoiceCheckerReasonMessages?: InvoiceCheckerReasonMessages,
) {
  const businessContext = item.business_context?.trim();
  if (businessContext) {
    return businessContext;
  }
  // 中文注释：blocker 字段来自后端 Inbox read model，不由前端重新推导。
  // Pending 行只在字段非空时追加低敏结构化原因，避免旧任务或 demo adapter
  // 因 null 字段显示占位噪音，同时让 verifier/checker/storage 阻断可被用户区分。
  const invoiceCheckerReasonText = buildTaskInboxPendingReasonText(
    item,
    invoiceCheckerReasonMessages,
  );
  if (invoiceCheckerReasonText) {
    return `${item.display_summary} (${invoiceCheckerReasonText})`;
  }
  if (
    invoiceCheckerReasonMessages &&
    item.job_type === "invoice_ocr" &&
    item.reason_code?.startsWith("ocr_evidence_")
  ) {
    // AI 编辑注释：Pending 行 fallback 会把 reason_code 拼成诊断详情，但
    // `ocr_evidence_*` 只是审批卡内部 evidence 状态，不应作为用户可见原因。
    // 这里仅保留后端 display_summary，不改变列表 membership、排序或 action 状态。
    return item.display_summary;
  }
  const details = [
    item.blocker_surface ? `blocker: ${displayEnum(item.blocker_surface)}` : null,
    item.recommended_action ? `action: ${displayEnum(item.recommended_action)}` : null,
    item.reason_code ? `reason: ${item.reason_code}` : null,
  ].filter((value): value is string => value !== null);
  if (details.length === 0) {
    return item.display_summary;
  }
  return `${item.display_summary} (${details.join("; ")})`;
}

function readPendingPriorityKey(item: TaskInboxItem): PendingInboxRow["priorityKey"] {
  // 中文注释：当前后端 Inbox read model 还没有直接暴露 canonical priority，
  // Pending 列表为了先提供稳定的“分拣信息”，只做保守前端兜底：
  // 1. 有明确截止时间的 actionable 待办统一提升为 high；
  // 2. 审批/对账或明确人工确认动作归为 medium；
  // 3. 其余落在 low。后续若后端补 canonical priority，应直接替换这里。
  if (item.deadline_at) {
    return "priority.high";
  }
  if (
    item.job_type === "approval" ||
    item.job_type === "reconciliation" ||
    item.next_action === "confirm_fields" ||
    item.next_action?.includes("decision")
  ) {
    return "priority.medium";
  }
  return "priority.low";
}

function readPendingAssigneeLabel(item: TaskInboxItem) {
  // 中文注释：Pending 列表的责任归属只展示“当前角色队列”的稳定文案，
  // 不直接泄露 required_actor_ref 这类可能是内部 user id 的原始值。
  // 这样用户能知道是 finance / owner / employee 哪一侧负责，而不会看到工程态标识。
  if (item.required_actor_role) {
    return displayEnum(item.required_actor_role);
  }
  return "current queue";
}

function getTeamsTaskInboxStatusKey(item: TaskInboxItem) {
  const ocrState = getTeamsOcrState(item);
  if (ocrState !== null) {
    return `status.ocr${capitalize(ocrState)}`;
  }
  return getTaskInboxStatusKey(item);
}

function getTeamsTaskInboxGuidanceKey(item: TaskInboxItem) {
  const ocrState = getTeamsOcrState(item);
  if (ocrState !== null) {
    return `guidance.ocr${capitalize(ocrState)}`;
  }
  return getTaskInboxGuidanceKey(item);
}

function getTeamsTaskInboxBadgeTone(item: TaskInboxItem): BadgeTone {
  const ocrState = getTeamsOcrState(item);
  if (ocrState === "active") {
    return "warning";
  }
  if (ocrState === "handoff" || ocrState === "superseded") {
    return "success";
  }
  if (ocrState === "expired") {
    return "destructive";
  }
  if (ocrState === "readonly") {
    return "default";
  }
  return getTaskInboxBadgeTone(item);
}

function getTeamsOcrState(
  item: TaskInboxItem,
): "active" | "readonly" | "handoff" | "superseded" | "expired" | null {
  if (item.job_type !== "invoice_ocr") {
    return null;
  }
  // Teams 员工端只展示后端已经判定的 action_state，
  // 不根据字段内容自行恢复可编辑状态。finance handoff、superseded 和 expired
  // 必须显式呈现为不可继续点击旧卡的状态，避免 late action 覆盖新版本。
  if (item.stale_reason === "superseded" || item.latest_job_id !== item.job_id) {
    return "superseded";
  }
  if (item.action_state === "expired") {
    return "expired";
  }
  if (item.required_actor_role === "finance") {
    return "handoff";
  }
  if (item.action_state === "actionable") {
    return "active";
  }
  if (item.action_state === "readonly" || item.action_state === "not_allowed") {
    return "readonly";
  }
  return null;
}

function readTeamsInboxSectionId(item: TaskInboxItem): TeamsInboxSection["id"] {
  if (item.action_state === "actionable") {
    return "needsAction";
  }
  if (item.job_state === "succeeded") {
    return "completed";
  }
  return "tracking";
}

function buildTeamsInboxRow(
  item: TaskInboxItem,
  formatDueDate: (value: string) => string,
): TeamsInboxRow {
  return {
    code: item.business_ref_id,
    detail: item.display_summary,
    href: buildTaskInboxHref(item, "teams"),
    meta: item.deadline_at ? formatDueDate(item.deadline_at) : item.job_type,
    statusKey: getTeamsTaskInboxStatusKey(item),
    statusTone: getTeamsTaskInboxBadgeTone(item),
  };
}

function capitalize(value: string) {
  return `${value[0]?.toUpperCase() ?? ""}${value.slice(1)}`;
}

function displayEnum(value: string) {
  return value.replaceAll("_", " ");
}

function buildDesktopOcrCandidateDetail(item: TaskInboxItem): DesktopOcrCandidateDetail | null {
  if (!item.ocr_candidate) {
    return null;
  }
  const confirmationStatus = item.ocr_candidate.confirmation_status;
  const sourceKey = readOcrCandidateSourceKey(item.ocr_candidate.source);
  // 中文注释：候选字段的展示值只做字符串化，不在前端重算金额、税额或日期。
  // Task Detail 只能帮助用户审阅 OCR normalized values，正式可信边界仍由
  // 后端 `/ocr/confirm-fields` 写入 confirmed_fields。
  return {
    confirmationStatusKey: `ocrCandidate.status.${confirmationStatus}`,
    fieldStatusKey: `ocrCandidate.fieldStatus.${confirmationStatus}`,
    fields: item.ocr_candidate.fields.map((field) => ({
      key: field.key,
      label: field.label,
      statusKey: `ocrCandidate.fieldStatus.${confirmationStatus}`,
      value: displayOcrCandidateValue(field.value),
    })),
    hintKey: `ocrCandidate.hint.${confirmationStatus}`,
    reasonBadges: item.ocr_candidate.reason_codes.map((code) => ({
      code,
      labelKey: readOcrReasonLabelKey(code),
    })),
    reasonCodes: item.ocr_candidate.reason_codes,
    sectionTitleKey: `ocrCandidate.sectionTitle.${confirmationStatus}`,
    sourceKey,
    titleKey: `ocrCandidate.title.${confirmationStatus}`,
  };
}

function readOcrCandidateSourceKey(source: string) {
  if (source === "normalized_value") {
    return "ocrCandidate.source.normalizedValue";
  }
  return "ocrCandidate.source.normalizedValue";
}

function displayOcrCandidateValue(value: string | number | boolean | null) {
  if (value === null) {
    return "";
  }
  return String(value);
}

function readOcrReasonLabelKey(code: string) {
  switch (code) {
    case "LEGAL_ELEMENT_RISK":
      return "ocrCandidate.reason.LEGAL_ELEMENT_RISK";
    case "TVA_RATE_OUT_OF_RANGE":
      return "ocrCandidate.reason.TVA_RATE_OUT_OF_RANGE";
    default:
      return "ocrCandidate.reason.generic";
  }
}
