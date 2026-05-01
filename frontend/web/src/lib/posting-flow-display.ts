import type { LocaleCode } from "@/i18n/locales";
import type {
  PostingFlowStageSummary,
  PostingFlowStatus,
  PostingFlowSummary,
  PostingFlowTimelineEvent,
} from "@/lib/posting-flow-api";

export type PostingFlowTranslator = (key: string) => string;

export type PostingFlowSummaryMetrics = {
  draft: number;
  notStarted: number;
  partiallyPosted: number;
  pendingPosting: number;
  posted: number;
  reversed: number;
  total: number;
};

export type PostingFlowChartSegment = {
  color: string;
  count: number;
  percentage: number;
  status: PostingFlowStatus;
};

export const EMPTY_POSTING_FLOW_SUMMARY: PostingFlowSummary = {
  draft: 0,
  not_started: 0,
  partially_posted: 0,
  pending_posting: 0,
  posted: 0,
  reversed: 0,
  total: 0,
};

const CHART_SEGMENT_COLORS: Record<PostingFlowStatus, string> = {
  draft: "#a8a29e",
  not_started: "#94a3b8",
  partially_posted: "#f59e0b",
  pending_posting: "#38bdf8",
  posted: "#10b981",
  reversed: "#f43f5e",
};

const CHART_SEGMENT_ORDER: PostingFlowStatus[] = [
  "not_started",
  "pending_posting",
  "partially_posted",
  "posted",
  "draft",
  "reversed",
];
const APPROVAL_STATUS_KEYS = new Set([
  "approved",
  "closed",
  "draft",
  "pending_finance",
  "pending_owner",
  "pending_supplemental",
  "rejected",
]);
const EVENT_TYPE_KEYS = new Set([
  "customer_collection",
  "employee_reimbursement_recognition",
  "employee_reimbursement_settlement",
  "expense_recognition",
  "revenue_recognition",
  "supplier_settlement",
]);
const AGING_BUCKET_KEYS = new Set(["0_30", "31_60", "61_90", "not_due", "over_90"]);
const STAGE_STATUS_KEYS = new Set([
  "blocked",
  "confirmed",
  "draft",
  "not_started",
  "open",
  "partially_posted",
  "partially_settled",
  "pending_posting",
  "posted",
  "ready",
  "review_required",
  "reversed",
  "settled",
  "unknown",
]);
const TICKET_TYPE_KEYS = new Set([
  "customer_collection",
  "expense",
  "external_service_purchase",
  "reimbursement",
  "revenue",
  "vendor_payment",
]);

export function toPostingFlowSummaryMetrics(
  summary: PostingFlowSummary | null | undefined,
): PostingFlowSummaryMetrics {
  // AI 编辑注释：指标卡消费后端 summary，不能从当前页 items 重新聚合。
  // 这样分页、筛选和权限裁剪不会改变“已审批单账务阶段”的全局统计口径。
  const safeSummary = summary ?? EMPTY_POSTING_FLOW_SUMMARY;
  return {
    draft: safeSummary.draft,
    notStarted: safeSummary.not_started,
    partiallyPosted: safeSummary.partially_posted,
    pendingPosting: safeSummary.pending_posting,
    posted: safeSummary.posted,
    reversed: safeSummary.reversed,
    total: safeSummary.total,
  };
}

export function buildPostingFlowChartSegments(
  summary: PostingFlowSummary | null | undefined,
): PostingFlowChartSegment[] {
  // AI 编辑注释：饼图只展示后端 summary 中已有计数，不推导余额、清账完成度或报表门禁。
  const safeSummary = summary ?? EMPTY_POSTING_FLOW_SUMMARY;
  const total = Math.max(0, safeSummary.total);
  return CHART_SEGMENT_ORDER.flatMap((status) => {
    const count = Math.max(0, safeSummary[status]);
    if (count <= 0) {
      return [];
    }
    return [{
      color: CHART_SEGMENT_COLORS[status],
      count,
      percentage: total > 0 ? count / total : 0,
      status,
    }];
  });
}

export function formatPostingFlowAmount(
  amountMinor: number | null | undefined,
  currency: string | null | undefined,
  locale: LocaleCode,
) {
  if (amountMinor === null || amountMinor === undefined) {
    return "";
  }
  return new Intl.NumberFormat(locale, {
    currency: currency ?? "EUR",
    style: "currency",
  }).format(amountMinor / 100);
}

export function formatPostingFlowDate(value: string | null | undefined, locale: LocaleCode) {
  if (!value) {
    return "";
  }
  return new Intl.DateTimeFormat(locale, {
    day: "numeric",
    month: "short",
    year: "numeric",
  }).format(new Date(value));
}

export function normalizePostingFlowStatus(value: string | null | undefined): PostingFlowStatus {
  const normalized = (value ?? "").trim().toLowerCase().replace(/[\s-]+/g, "_");
  if (isPostingFlowStatus(normalized)) {
    return normalized;
  }
  return "not_started";
}

export function formatPostingFlowStageSummary(
  summary: PostingFlowStageSummary | null | undefined,
  fallback: string,
  translate: PostingFlowTranslator,
) {
  // AI 编辑注释：阶段摘要优先展示后端给出的 label/status，前端不根据 count
  // 自行判断“完成”或“可入报表”；但 enum/status 必须通过 i18n 映射，避免
  // `partially_settled`、`review_required` 这类后端 code 原样暴露给用户。
  if (summary?.label) {
    return formatPostingFlowBackendLabel(summary.label, fallback, translate);
  }
  return formatPostingFlowStageStatus(summary?.status, fallback, translate);
}

export function formatPostingFlowApprovalStatus(
  value: string | null | undefined,
  fallback: string,
  translate: PostingFlowTranslator,
) {
  return formatKnownPostingFlowCode("approvalStatus", value, fallback, translate, APPROVAL_STATUS_KEYS);
}

export function formatPostingFlowStageStatus(
  value: string | null | undefined,
  fallback: string,
  translate: PostingFlowTranslator,
) {
  return formatKnownPostingFlowCode("stageStatus", value, fallback, translate, STAGE_STATUS_KEYS);
}

export function formatPostingFlowTicketType(
  value: string | null | undefined,
  fallback: string,
  translate: PostingFlowTranslator,
) {
  return formatKnownPostingFlowCode("ticketType", value, fallback, translate, TICKET_TYPE_KEYS);
}

export function formatPostingFlowTimelineEventLabel(
  event: PostingFlowTimelineEvent,
  fallback: string,
  translate: PostingFlowTranslator,
) {
  const label = event.label ? formatPostingFlowBackendLabel(event.label, fallback, translate) : "";
  if (label && label !== fallback) {
    return label;
  }
  return formatPostingFlowStageStatus(event.status, fallback, translate);
}

export function formatPostingFlowTimelineEventDescription(
  value: unknown,
  fallback: string,
  translate: PostingFlowTranslator,
) {
  // AI 编辑注释：timeline description 也可能承载后端枚举，例如 open item aging bucket。
  // 这里统一先把非字符串 trace id 安全转成展示文本，再做 code -> i18n 映射；
  // 未知 description 才按普通业务引用展示，避免 Open detail 因 BIGINT id 崩溃。
  const displayValue = stringifyPostingFlowDisplayValue(value);
  const normalized = normalizePostingFlowCode(value);
  if (!normalized) {
    return "";
  }
  if (AGING_BUCKET_KEYS.has(normalized)) {
    return translate(`agingBucket.${normalized}`);
  }
  if (STAGE_STATUS_KEYS.has(normalized)) {
    return translate(`stageStatus.${normalized}`);
  }
  if (EVENT_TYPE_KEYS.has(normalized)) {
    return translate(`eventType.${normalized}`);
  }
  return displayValue || fallback;
}

function formatPostingFlowBackendLabel(
  value: string | null | undefined,
  fallback: string,
  translate: PostingFlowTranslator,
) {
  const normalized = normalizePostingFlowCode(value);
  if (!normalized) {
    return fallback;
  }
  if (EVENT_TYPE_KEYS.has(normalized)) {
    return translate(`eventType.${normalized}`);
  }
  if (AGING_BUCKET_KEYS.has(normalized)) {
    return translate(`agingBucket.${normalized}`);
  }
  if (STAGE_STATUS_KEYS.has(normalized)) {
    return translate(`stageStatus.${normalized}`);
  }
  if (APPROVAL_STATUS_KEYS.has(normalized)) {
    return translate(`approvalStatus.${normalized}`);
  }
  if (TICKET_TYPE_KEYS.has(normalized)) {
    return translate(`ticketType.${normalized}`);
  }
  return value ?? fallback;
}

function formatKnownPostingFlowCode(
  namespace: string,
  value: string | null | undefined,
  fallback: string,
  translate: PostingFlowTranslator,
  knownCodes: Set<string>,
) {
  const normalized = normalizePostingFlowCode(value);
  if (!normalized) {
    return fallback;
  }
  if (knownCodes.has(normalized)) {
    return translate(`${namespace}.${normalized}`);
  }
  return fallback;
}

export function isPostingFlowStatus(value: string): value is PostingFlowStatus {
  return Object.prototype.hasOwnProperty.call(EMPTY_POSTING_FLOW_SUMMARY, value) && value !== "total";
}

function normalizePostingFlowCode(value: unknown) {
  return stringifyPostingFlowDisplayValue(value).trim().toLowerCase().replace(/[\s.-]+/g, "_");
}

function stringifyPostingFlowDisplayValue(value: unknown) {
  // AI 编辑注释：Posting Flow detail 是 read model 展示页，不能假设每个 trace
  // reference 都是字符串。这里只做“可显示文本”收敛，不解释对象语义，也不把
  // 异常 payload 当作账务事实重新计算。
  if (value === null || value === undefined) {
    return "";
  }
  if (typeof value === "string") {
    return value;
  }
  if (
    typeof value === "number" ||
    typeof value === "bigint" ||
    typeof value === "boolean"
  ) {
    return String(value);
  }
  try {
    return JSON.stringify(value) ?? "";
  } catch {
    return "";
  }
}
