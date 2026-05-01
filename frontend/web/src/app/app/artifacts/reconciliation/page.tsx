"use client";

import { Link } from "react-router-dom";
import { useEffect, useMemo, useState } from "react";
import { Button } from "@keeya/ui";

import { ArtifactCatalogHeader } from "@/components/workspace/artifact-catalog-header";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import {
  fetchReconciliationWorkbench,
  type ReconciliationWorkbenchItem,
  type ReconciliationWorkbenchResponse,
} from "@/lib/reconciliation-api";
import {
  formatReconciliationAmount,
  formatReconciliationDate,
  getReconciliationActionKind,
  normalizeReconciliationStatus,
  toReconciliationWorkbenchMetrics,
  type ReconciliationActionKind,
} from "@/lib/reconciliation-display";

const DEFAULT_PAGE_SIZE = 20;
const RECONCILIATION_SURFACE_CLASS_NAME =
  "border border-[#ebe2d5] bg-white/[0.92] shadow-[0_20px_48px_rgba(15,23,42,0.05)] backdrop-blur-[6px]";
const RECONCILIATION_HEADER_CELL_CLASS_NAME =
  "sticky top-0 z-10 border-b border-[#ece5d9] bg-[#f6f2e9]/94 px-5 py-3 text-[13px] font-semibold text-[#7d7469]";
const FILTERS = [
  { key: "all", status: null },
  { key: "partial", status: "Partial_Match" },
  { key: "missingApproval", status: "Missing_Approval" },
  { key: "matched", status: "Matched" },
] as const;

export default function ReconciliationPage() {
  const locale = useLocale();
  const t = useTranslations("artifacts.reconciliation");
  const [selectedStatus, setSelectedStatus] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [snapshot, setSnapshot] = useState<ReconciliationWorkbenchResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const metrics = useMemo(
    () => toReconciliationWorkbenchMetrics(snapshot?.summary),
    [snapshot?.summary],
  );
  const totalPages = Math.max(1, Math.ceil((snapshot?.total ?? 0) / DEFAULT_PAGE_SIZE));

  useEffect(() => {
    let active = true;

    async function loadWorkbench() {
      // AI 编辑注释：Reconciliation 工作台必须以 `approval_transaction_matches`
      // 为真相源读取后端 read model；页面只做筛选和跳转，不在浏览器里拼交易/审批候选。
      setIsLoading(true);
      try {
        const nextSnapshot = await fetchReconciliationWorkbench({
          page,
          pageSize: DEFAULT_PAGE_SIZE,
          status: selectedStatus,
        });
        if (!active) {
          return;
        }
        setSnapshot(nextSnapshot);
        setError(null);
      } catch (loadError) {
        if (!active) {
          return;
        }
        setError(loadError instanceof Error ? loadError.message : t("loadError"));
      } finally {
        if (active) {
          setIsLoading(false);
        }
      }
    }

    void loadWorkbench();

    return () => {
      active = false;
    };
  }, [page, selectedStatus, t]);

  function handleStatusChange(nextStatus: string | null) {
    setSelectedStatus(nextStatus);
    setPage(1);
  }

  return (
    <div className="flex flex-col gap-4 lg:min-h-[calc(100vh-56px)]">
      <ArtifactCatalogHeader
        filters={FILTERS.map((filter) => (
          <Button
            className="min-h-8 px-3.5 text-[13px]"
            key={filter.key}
            onClick={() => handleStatusChange(filter.status)}
            size="sm"
            type="button"
            variant={selectedStatus === filter.status ? "toolbarActive" : "toolbar"}
          >
            {t(`filter.${filter.key}`)}
          </Button>
        ))}
        title={t("title")}
      />

      {error ? (
        <section className="rounded-[8px] border border-rose-200 bg-rose-50/80 p-4 shadow-[var(--shadow-card)]">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <p className="text-sm font-bold text-rose-700">{error}</p>
            <Button
              onClick={() => {
                window.location.reload();
              }}
              size="sm"
              type="button"
              variant="outline"
            >
              {t("retry")}
            </Button>
          </div>
        </section>
      ) : null}

      <section className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
        <MetricCard label={t("metricNeedsAction")} value={metrics.needsAction} />
        <MetricCard label={t("metricPartial")} value={metrics.partial} />
        <MetricCard label={t("metricMissingApproval")} value={metrics.missingApproval} />
        <MetricCard label={t("metricMatched")} value={metrics.matched} />
      </section>

      <section className={`overflow-hidden rounded-[8px] lg:flex lg:flex-1 lg:min-h-0 lg:flex-col ${RECONCILIATION_SURFACE_CLASS_NAME}`}>
        <div className="overflow-x-auto lg:flex-1 lg:min-h-0 lg:overflow-y-auto">
          <table className="w-full min-w-[1180px] text-left lg:h-full">
            <thead>
              <tr>
                <th className={RECONCILIATION_HEADER_CELL_CLASS_NAME}>{t("columnMatch")}</th>
                <th className={RECONCILIATION_HEADER_CELL_CLASS_NAME}>{t("columnApproval")}</th>
                <th className={RECONCILIATION_HEADER_CELL_CLASS_NAME}>{t("columnTransaction")}</th>
                <th className={`${RECONCILIATION_HEADER_CELL_CLASS_NAME} text-right`}>{t("columnAmount")}</th>
                <th className={RECONCILIATION_HEADER_CELL_CLASS_NAME}>{t("columnStatus")}</th>
                <th className={`${RECONCILIATION_HEADER_CELL_CLASS_NAME} text-right`}>{t("columnAction")}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#f1ebe2] lg:h-full">
              {isLoading && !snapshot ? renderSkeletonRows() : null}
              {!isLoading && snapshot?.items.length
                ? snapshot.items.map((item) => (
                    <ReconciliationRow item={item} key={item.match_id} locale={locale} t={t} />
                  ))
                : null}
              {!isLoading && !snapshot?.items.length ? (
                <tr className="lg:h-full">
                  <td className="px-5 py-4 text-center align-middle lg:h-full" colSpan={6}>
                    <p className="text-base font-medium text-[#8c8376]">{t("emptyList")}</p>
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>

        <div className="shrink-0 border-t border-[#efe8dc] bg-white/[0.94] px-5 py-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-sm font-medium text-[#8c8376]">
              {t("pageSummary", { current: page, total: totalPages })}
            </p>
            <div className="flex gap-2.5">
              <Button
                className="min-h-8 px-3.5 text-[13px]"
                disabled={page <= 1}
                onClick={() => setPage((currentPage) => currentPage - 1)}
                size="sm"
                type="button"
                variant="toolbarAction"
              >
                {t("previousPage")}
              </Button>
              <Button
                className="min-h-8 px-3.5 text-[13px]"
                disabled={page >= totalPages}
                onClick={() => setPage((currentPage) => currentPage + 1)}
                size="sm"
                type="button"
                variant="toolbarAction"
              >
                {t("nextPage")}
              </Button>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}

function MetricCard({ label, value }: { label: string; value: number }) {
  return (
    <article className={`rounded-[8px] px-5 py-4 ${RECONCILIATION_SURFACE_CLASS_NAME}`}>
      <p className="text-[16px] font-semibold text-[#6d6457]">{label}</p>
      <p className="mt-3 text-right text-[24px] font-extrabold tabular-nums tracking-normal text-[color:var(--ink)]">
        {value}
      </p>
    </article>
  );
}

function ReconciliationRow({
  item,
  locale,
  t,
}: {
  item: ReconciliationWorkbenchItem;
  locale: ReturnType<typeof useLocale>;
  t: ReturnType<typeof useTranslations>;
}) {
  const actionKind = getReconciliationActionKind(item);
  const amountSource = item.transaction ?? item.approval;

  return (
    <tr className="transition hover:bg-[#fcfaf5]/70">
      <td className="px-5 py-4 align-middle">
        <p className="text-[15px] font-extrabold text-[color:var(--ink)]">{item.match_id}</p>
        <p className="mt-1 text-[13px] font-semibold text-[#8c8376]">
          {formatScore(item.score, t)}
        </p>
      </td>
      <td className="px-5 py-4 align-middle">
        {item.approval && item.approval_ticket_id ? (
          <Link
            className="text-[15px] font-extrabold text-[color:var(--ink)] transition hover:text-[color:var(--accent)]"
            to={`/app/approvals/${item.approval_ticket_id}`}
          >
            {buildApprovalTitle(item)}
          </Link>
        ) : (
          <span className="text-[15px] font-bold text-[#8c8376]">{t("missingApproval")}</span>
        )}
        <p className="mt-1 text-[13px] font-semibold text-[#8c8376]">
          {item.approval ? `${item.approval.status} · ${item.approval.ticket_type}` : item.approval_ticket_id ?? item.match_id}
        </p>
      </td>
      <td className="px-5 py-4 align-middle">
        {item.transaction && item.transaction_id ? (
          <Link
            className="text-[15px] font-extrabold text-[color:var(--ink)] transition hover:text-[color:var(--accent)]"
            to={`/app/artifacts/transactions/${item.transaction_id}`}
          >
            {buildTransactionTitle(item)}
          </Link>
        ) : (
          <span className="text-[15px] font-bold text-[#8c8376]">{t("missingTransaction")}</span>
        )}
        <p className="mt-1 text-[13px] font-semibold text-[#8c8376]">
          {item.transaction ? formatReconciliationDate(item.transaction.booked_at, locale) : item.transaction_id ?? item.match_id}
        </p>
      </td>
      <td className="px-5 py-4 text-right align-middle">
        <p className="text-[15px] font-extrabold tabular-nums tracking-normal text-[color:var(--ink)]">
          {formatReconciliationAmount(amountSource?.amount_minor, amountSource?.currency, locale)}
        </p>
        <p className="mt-1 text-[13px] font-semibold text-[#8c8376]">
          {item.allocation ? t("allocationLines", { count: item.allocation.line_count }) : t("noAllocation")}
        </p>
      </td>
      <td className="px-5 py-4 align-middle">
        <StatusBadge value={item.reconciliation_status} />
        <p className="mt-2 text-[13px] font-semibold text-[#8c8376]">
          {item.match_confidence ? `${item.match_confidence} · ${item.match_status}` : item.match_status}
        </p>
      </td>
      <td className="px-5 py-4 text-right align-middle">
        <WorkbenchAction actionKind={actionKind} item={item} t={t} />
      </td>
    </tr>
  );
}

function WorkbenchAction({
  actionKind,
  item,
  t,
}: {
  actionKind: ReconciliationActionKind;
  item: ReconciliationWorkbenchItem;
  t: ReturnType<typeof useTranslations>;
}) {
  const label =
    actionKind === "reviewAllocation"
      ? t("openAllocation")
      : actionKind === "reviewMatch"
        ? t("openMatch")
        : t("openDetail");

  if (item.transaction_id) {
    return (
      <Button asChild className="min-h-8 px-3.5 text-[13px]" size="sm" variant="toolbarAction">
        <Link to={`/app/artifacts/transactions/${item.transaction_id}`}>{label}</Link>
      </Button>
    );
  }
  if (item.approval_ticket_id) {
    return (
      <Button asChild className="min-h-8 px-3.5 text-[13px]" size="sm" variant="toolbarAction">
        <Link to={`/app/approvals/${item.approval_ticket_id}`}>{label}</Link>
      </Button>
    );
  }
  return (
    <Button className="min-h-8 px-3.5 text-[13px]" disabled size="sm" type="button" variant="toolbarAction">
      {label}
    </Button>
  );
}

function StatusBadge({ value }: { value: string }) {
  const normalizedStatus = normalizeReconciliationStatus(value);
  const className =
    normalizedStatus === "matched"
      ? "border-emerald-200 bg-emerald-50 text-emerald-700"
      : normalizedStatus === "missing_approval"
        ? "border-rose-200 bg-rose-50 text-rose-700"
        : "border-amber-200 bg-amber-50 text-amber-700";

  return (
    <span className={`inline-flex rounded-full border px-2.5 py-1 text-[13px] font-extrabold ${className}`}>
      {formatStatusCode(value)}
    </span>
  );
}

function renderSkeletonRows() {
  return Array.from({ length: 5 }, (_, index) => (
    <tr key={`reconciliation-skeleton-${index}`}>
      {Array.from({ length: 6 }, (_, cellIndex) => (
        <td className="px-5 py-4 align-middle" key={`reconciliation-skeleton-${index}-${cellIndex}`}>
          <div className="h-5 rounded-[8px] bg-[#efe8dc]" />
          <div className="mt-2 h-4 w-2/3 rounded-[8px] bg-[#efe8dc]" />
        </td>
      ))}
    </tr>
  ));
}

function buildApprovalTitle(item: ReconciliationWorkbenchItem) {
  return item.approval?.external_reference ?? item.approval?.counterparty_name ?? item.approval_ticket_id ?? item.match_id;
}

function buildTransactionTitle(item: ReconciliationWorkbenchItem) {
  return item.transaction?.description ?? item.transaction?.counterparty_name ?? item.transaction_id ?? item.match_id;
}

function formatScore(score: number | null, t: ReturnType<typeof useTranslations>) {
  if (score === null) {
    return t("scoreUnavailable");
  }
  return t("score", { value: Math.round(score) });
}

function formatStatusCode(value: string) {
  return value.replace(/[_-]+/g, " ");
}
