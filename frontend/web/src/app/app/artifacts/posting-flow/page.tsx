"use client";

import { Link } from "react-router-dom";
import { useEffect, useMemo, useState } from "react";
import { Button } from "@keeya/ui";

import { ArtifactCatalogHeader } from "@/components/workspace/artifact-catalog-header";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import {
  fetchPostingFlowList,
  type PostingFlowListItem,
  type PostingFlowListResponse,
  type PostingFlowStatus,
} from "@/lib/posting-flow-api";
import {
  buildPostingFlowChartSegments,
  formatPostingFlowAmount,
  formatPostingFlowDate,
  formatPostingFlowStageSummary,
  formatPostingFlowTicketType,
  normalizePostingFlowStatus,
  toPostingFlowSummaryMetrics,
} from "@/lib/posting-flow-display";

const DEFAULT_PAGE_SIZE = 20;
const POSTING_FLOW_SURFACE_CLASS_NAME =
  "border border-[#ebe2d5] bg-white/[0.92] shadow-[0_20px_48px_rgba(15,23,42,0.05)] backdrop-blur-[6px]";
const POSTING_FLOW_HEADER_CELL_CLASS_NAME =
  "sticky top-0 z-10 border-b border-[#ece5d9] bg-[#f6f2e9]/94 px-5 py-3 text-[13px] font-semibold text-[#7d7469]";
const FILTERS = [
  { key: "all", status: null },
  { key: "notStarted", status: "not_started" },
  { key: "pendingPosting", status: "pending_posting" },
  { key: "partiallyPosted", status: "partially_posted" },
  { key: "posted", status: "posted" },
  { key: "reversed", status: "reversed" },
] as const satisfies ReadonlyArray<{ key: string; status: PostingFlowStatus | null }>;

export default function PostingFlowPage() {
  const locale = useLocale();
  const t = useTranslations("artifacts.postingFlow");
  const [selectedStatus, setSelectedStatus] = useState<PostingFlowStatus | null>(null);
  const [page, setPage] = useState(1);
  const [snapshot, setSnapshot] = useState<PostingFlowListResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const metrics = useMemo(() => toPostingFlowSummaryMetrics(snapshot?.summary), [snapshot?.summary]);
  const chartSegments = useMemo(() => buildPostingFlowChartSegments(snapshot?.summary), [snapshot?.summary]);
  const totalPages = Math.max(1, Math.ceil((snapshot?.total ?? 0) / DEFAULT_PAGE_SIZE));

  useEffect(() => {
    let active = true;

    async function loadPostingFlow() {
      // AI 编辑注释：列表页只读取 Posting Flow 后端 read model。
      // summary、阶段状态和 readiness 均来自 payload；页面不能从当前页行或其他接口推导账务结论。
      setIsLoading(true);
      try {
        const nextSnapshot = await fetchPostingFlowList({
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

    void loadPostingFlow();

    return () => {
      active = false;
    };
  }, [page, selectedStatus, t]);

  function handleStatusChange(nextStatus: PostingFlowStatus | null) {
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

      <section className={`rounded-[8px] px-5 py-4 ${POSTING_FLOW_SURFACE_CLASS_NAME}`}>
        <p className="text-[14px] font-semibold leading-6 text-[#6d6457]">{t("description")}</p>
        <p className="mt-2 text-[13px] font-semibold leading-5 text-[#8c8376]">{t("warningBoundary")}</p>
      </section>

      {error ? (
        <section className="rounded-[8px] border border-rose-200 bg-rose-50/80 p-4 shadow-[var(--shadow-card)]">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <p className="text-sm font-bold text-rose-700">{t("errorTitle")}</p>
              <p className="mt-1 text-sm font-semibold text-rose-700">{error || t("errorDescription")}</p>
            </div>
            <Button onClick={() => window.location.reload()} size="sm" type="button" variant="outline">
              {t("retry")}
            </Button>
          </div>
        </section>
      ) : null}

      <section className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_280px]">
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
          <MetricCard label={t("metricTotal")} value={metrics.total} />
          <MetricCard label={t("metricPendingPosting")} value={metrics.pendingPosting} />
          <MetricCard label={t("metricPartiallyPosted")} value={metrics.partiallyPosted} />
          <MetricCard label={t("metricPosted")} value={metrics.posted} />
        </div>
        <PostingFlowPieChart segments={chartSegments} t={t} total={metrics.total} />
      </section>

      <section className={`overflow-hidden rounded-[8px] lg:flex lg:flex-1 lg:min-h-0 lg:flex-col ${POSTING_FLOW_SURFACE_CLASS_NAME}`}>
        <div className="overflow-x-auto lg:flex-1 lg:min-h-0 lg:overflow-y-auto">
          <table className="w-full min-w-[1240px] text-left lg:h-full">
            <thead>
              <tr>
                <th className={POSTING_FLOW_HEADER_CELL_CLASS_NAME}>{t("approval")}</th>
                <th className={POSTING_FLOW_HEADER_CELL_CLASS_NAME}>{t("columnStatus")}</th>
                <th className={POSTING_FLOW_HEADER_CELL_CLASS_NAME}>{t("columnCounterparty")}</th>
                <th className={`${POSTING_FLOW_HEADER_CELL_CLASS_NAME} text-right`}>{t("columnAmount")}</th>
                <th className={POSTING_FLOW_HEADER_CELL_CLASS_NAME}>{t("columnRecognition")}</th>
                <th className={POSTING_FLOW_HEADER_CELL_CLASS_NAME}>{t("columnSettlement")}</th>
                <th className={POSTING_FLOW_HEADER_CELL_CLASS_NAME}>{t("columnOpenItem")}</th>
                <th className={POSTING_FLOW_HEADER_CELL_CLASS_NAME}>{t("columnJournal")}</th>
                <th className={POSTING_FLOW_HEADER_CELL_CLASS_NAME}>{t("columnReport")}</th>
                <th className={`${POSTING_FLOW_HEADER_CELL_CLASS_NAME} text-right`}>{t("columnAction")}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#f1ebe2] lg:h-full">
              {isLoading && !snapshot ? renderSkeletonRows() : null}
              {!isLoading && snapshot?.items.length
                ? snapshot.items.map((item) => (
                    <PostingFlowRow item={item} key={item.ticket_id} locale={locale} t={t} />
                  ))
                : null}
              {!isLoading && !snapshot?.items.length ? (
                <tr className="lg:h-full">
                  <td className="px-5 py-4 text-center align-middle lg:h-full" colSpan={10}>
                    <p className="text-base font-extrabold text-[color:var(--ink)]">{t("emptyTitle")}</p>
                    <p className="mt-2 text-sm font-semibold text-[#8c8376]">{t("emptyDescription")}</p>
                    <Button className="mt-4" onClick={() => window.location.reload()} size="sm" type="button" variant="outline">
                      {t("refreshList")}
                    </Button>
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
    <article className={`rounded-[8px] px-5 py-4 ${POSTING_FLOW_SURFACE_CLASS_NAME}`}>
      <p className="text-[15px] font-semibold text-[#6d6457]">{label}</p>
      <p className="mt-3 text-right text-[24px] font-extrabold tabular-nums tracking-normal text-[color:var(--ink)]">
        {value}
      </p>
    </article>
  );
}

function PostingFlowPieChart({
  segments,
  t,
  total,
}: {
  segments: ReturnType<typeof buildPostingFlowChartSegments>;
  t: ReturnType<typeof useTranslations>;
  total: number;
}) {
  let runningOffset = 0;
  const radius = 44;
  const circumference = 2 * Math.PI * radius;

  return (
    <article className={`rounded-[8px] px-5 py-4 ${POSTING_FLOW_SURFACE_CLASS_NAME}`}>
      <div className="flex items-center gap-4">
        <svg className="h-28 w-28 -rotate-90" viewBox="0 0 120 120">
          <circle cx="60" cy="60" fill="transparent" r={radius} stroke="#e7ded2" strokeWidth="16" />
          {segments.map((segment) => {
            const strokeLength = segment.percentage * circumference;
            const strokeOffset = -runningOffset * circumference;
            runningOffset += segment.percentage;
            return (
              <circle
                cx="60"
                cy="60"
                fill="transparent"
                key={segment.status}
                r={radius}
                stroke={segment.color}
                strokeDasharray={`${strokeLength} ${circumference - strokeLength}`}
                strokeDashoffset={strokeOffset}
                strokeLinecap="round"
                strokeWidth="16"
              />
            );
          })}
        </svg>
        <div className="min-w-0">
          <p className="text-[13px] font-semibold text-[#8c8376]">{t("metricTotal")}</p>
          <p className="text-[28px] font-extrabold tabular-nums text-[color:var(--ink)]">{total}</p>
        </div>
      </div>
      <div className="mt-3 grid gap-2">
        {segments.map((segment) => (
          <div className="flex items-center justify-between gap-3 text-[13px] font-semibold text-[#6d6457]" key={segment.status}>
            <span className="inline-flex items-center gap-2">
              <span className="h-2.5 w-2.5 rounded-full" style={{ backgroundColor: segment.color }} />
              {t(`status.${segment.status}`)}
            </span>
            <span className="tabular-nums">{segment.count}</span>
          </div>
        ))}
      </div>
    </article>
  );
}

function PostingFlowRow({
  item,
  locale,
  t,
}: {
  item: PostingFlowListItem;
  locale: ReturnType<typeof useLocale>;
  t: ReturnType<typeof useTranslations>;
}) {
  const amount = formatPostingFlowAmount(item.approval.amount_minor, item.approval.currency, locale);
  const fallback = t("notAvailable");
  const ticketType = formatPostingFlowTicketType(item.approval.ticket_type, fallback, t);

  return (
    <tr className="transition hover:bg-[#fcfaf5]/70">
      <td className="px-5 py-4 align-middle">
        <Link
          className="text-[15px] font-extrabold text-[color:var(--ink)] transition hover:text-[color:var(--accent)]"
          to={`/app/artifacts/posting-flow/${item.ticket_id}`}
        >
          {item.approval.external_reference ?? item.ticket_id}
        </Link>
        <p className="mt-1 text-[13px] font-semibold text-[#8c8376]">
          {ticketType}
        </p>
      </td>
      <td className="px-5 py-4 align-middle">
        <StatusBadge status={item.status} t={t} />
        <p className="mt-2 text-[13px] font-semibold text-[#8c8376]">
          {item.updated_at ? t("updatedAt", { value: formatPostingFlowDate(item.updated_at, locale) }) : fallback}
        </p>
      </td>
      <td className="px-5 py-4 align-middle">
        <p className="text-[15px] font-bold text-[color:var(--ink)]">{item.counterparty_name ?? fallback}</p>
      </td>
      <td className="px-5 py-4 text-right align-middle">
        <p className="text-[15px] font-extrabold tabular-nums tracking-normal text-[color:var(--ink)]">
          {amount || fallback}
        </p>
      </td>
      <StageCell fallback={fallback} locale={locale} summary={item.recognition_summary} t={t} />
      <StageCell fallback={fallback} locale={locale} summary={item.settlement_summary} t={t} />
      <StageCell fallback={fallback} locale={locale} summary={item.open_item_summary} t={t} />
      <StageCell fallback={fallback} locale={locale} summary={item.journal_summary} t={t} />
      <StageCell fallback={fallback} locale={locale} summary={item.report_readiness_summary} t={t} />
      <td className="px-5 py-4 text-right align-middle">
        <Button asChild className="min-h-8 px-3.5 text-[13px]" size="sm" variant="toolbarAction">
          <Link to={`/app/artifacts/posting-flow/${item.ticket_id}`}>{t("openDetail")}</Link>
        </Button>
      </td>
    </tr>
  );
}

function StageCell({
  fallback,
  locale,
  summary,
  t,
}: {
  fallback: string;
  locale: ReturnType<typeof useLocale>;
  summary: PostingFlowListItem["recognition_summary"];
  t: ReturnType<typeof useTranslations>;
}) {
  return (
    <td className="px-5 py-4 align-middle">
      <p className="text-[14px] font-bold text-[color:var(--ink)]">
        {formatPostingFlowStageSummary(summary, fallback, t)}
      </p>
      <p className="mt-1 text-[13px] font-semibold text-[#8c8376]">
        {formatPostingFlowDate(summary?.latest_at, locale) || fallback}
      </p>
    </td>
  );
}

function StatusBadge({ status, t }: { status: string; t: ReturnType<typeof useTranslations> }) {
  const normalizedStatus = normalizePostingFlowStatus(status);
  const className =
    normalizedStatus === "posted"
      ? "border-emerald-200 bg-emerald-50 text-emerald-700"
      : normalizedStatus === "reversed"
        ? "border-rose-200 bg-rose-50 text-rose-700"
        : normalizedStatus === "partially_posted"
          ? "border-amber-200 bg-amber-50 text-amber-700"
          : "border-sky-200 bg-sky-50 text-sky-700";

  return (
    <span className={`inline-flex rounded-full border px-2.5 py-1 text-[13px] font-extrabold ${className}`}>
      {t(`status.${normalizedStatus}`)}
    </span>
  );
}

function renderSkeletonRows() {
  return Array.from({ length: 5 }, (_, index) => (
    <tr key={`posting-flow-skeleton-${index}`}>
      {Array.from({ length: 10 }, (_, cellIndex) => (
        <td className="px-5 py-4 align-middle" key={`posting-flow-skeleton-${index}-${cellIndex}`}>
          <div className="h-5 rounded-[8px] bg-[#efe8dc]" />
          <div className="mt-2 h-4 w-2/3 rounded-[8px] bg-[#efe8dc]" />
        </td>
      ))}
    </tr>
  ));
}
