import type { LocaleCode } from "@/i18n/locales";
import type {
  ReconciliationWorkbenchItem,
  ReconciliationWorkbenchSummary,
} from "@/lib/reconciliation-api";

export type ReconciliationWorkbenchMetrics = {
  matched: number;
  missingApproval: number;
  needsAction: number;
  partial: number;
  total: number;
};

export type ReconciliationActionKind = "open" | "reviewAllocation" | "reviewMatch";

export const EMPTY_RECONCILIATION_WORKBENCH_SUMMARY: ReconciliationWorkbenchSummary = {
  matched: 0,
  missing_approval: 0,
  needs_action: 0,
  partial: 0,
  total: 0,
};

export function toReconciliationWorkbenchMetrics(
  summary: ReconciliationWorkbenchSummary | null | undefined,
): ReconciliationWorkbenchMetrics {
  // AI 编辑注释：顶部指标卡消费后端返回的全局 summary，不能再从
  // 当前 tab 的当前页 items 聚合，否则 All / Partial match 的统计会随筛选漂移。
  const safeSummary = summary ?? EMPTY_RECONCILIATION_WORKBENCH_SUMMARY;
  return {
    matched: safeSummary.matched,
    missingApproval: safeSummary.missing_approval,
    needsAction: safeSummary.needs_action,
    partial: safeSummary.partial,
    total: safeSummary.total,
  };
}

export function buildReconciliationWorkbenchMetrics(
  items: ReconciliationWorkbenchItem[],
): ReconciliationWorkbenchMetrics {
  // AI 编辑注释：Reconciliation 的指标围绕 `approval_transaction_matches`
  // 的人工处理状态，而不是交易金额汇总。金额仍在行内展示，由后端正式对象提供。
  return items.reduce<ReconciliationWorkbenchMetrics>(
    (metrics, item) => {
      const normalizedStatus = normalizeReconciliationStatus(item.reconciliation_status);
      metrics.total += 1;
      if (normalizedStatus === "matched") {
        metrics.matched += 1;
      } else {
        metrics.needsAction += 1;
      }
      if (normalizedStatus === "partial_match") {
        metrics.partial += 1;
      }
      if (normalizedStatus === "missing_approval") {
        metrics.missingApproval += 1;
      }
      return metrics;
    },
    {
      matched: 0,
      missingApproval: 0,
      needsAction: 0,
      partial: 0,
      total: 0,
    },
  );
}

export function getReconciliationActionKind(
  item: Pick<ReconciliationWorkbenchItem, "approval" | "reconciliation_status" | "transaction">,
): ReconciliationActionKind {
  const normalizedStatus = normalizeReconciliationStatus(item.reconciliation_status);
  if (!item.approval || !item.transaction) {
    return "reviewMatch";
  }
  if (normalizedStatus === "matched") {
    return "open";
  }
  return "reviewAllocation";
}

export function formatReconciliationAmount(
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

export function formatReconciliationDate(value: string | null | undefined, locale: LocaleCode) {
  if (!value) {
    return "";
  }
  return new Intl.DateTimeFormat(locale, {
    day: "numeric",
    month: "short",
    year: "numeric",
  }).format(new Date(value));
}

export function normalizeReconciliationStatus(value: string | null | undefined) {
  return (value ?? "").trim().toLowerCase().replace(/[\s-]+/g, "_");
}
