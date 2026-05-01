"use client";

import { Link } from "react-router-dom";
import { startTransition, useEffect, useMemo, useState } from "react";
import { Icon, type IconifyIcon } from "@iconify/react/dist/offline";
import arrowRight from "@iconify-icons/lucide/arrow-right";
import badgeCheck from "@iconify-icons/lucide/badge-check";
import circleDollarSign from "@iconify-icons/lucide/circle-dollar-sign";
import clipboardCheck from "@iconify-icons/lucide/clipboard-check";
import fileBarChart2 from "@iconify-icons/lucide/file-bar-chart-2";
import files from "@iconify-icons/lucide/files";
import listChecks from "@iconify-icons/lucide/list-checks";
import receipt from "@iconify-icons/lucide/receipt";
import refreshCw from "@iconify-icons/lucide/refresh-cw";
import trendingDown from "@iconify-icons/lucide/trending-down";
import trendingUp from "@iconify-icons/lucide/trending-up";
import wallet from "@iconify-icons/lucide/wallet";
import type { ApprovalTicketListItemContract, ReportArtifactContract } from "@keeya/contracts";

import { ArtifactCatalogHeader } from "@/components/workspace/artifact-catalog-header";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import { fetchApprovalTickets } from "@/lib/approval-api";
import { fetchReports } from "@/lib/reports-api";
import {
  buildReportArtifactSummary,
  formatMinorCurrency,
  type ReportArtifactSummaryMetricKey,
} from "@/lib/reports-display";
import { buildTaskInboxHref } from "@/lib/task-inbox-view-model";
import { fetchTaskInbox, type TaskInboxItem } from "@/lib/tasks-api";
import {
  dispatchTaskInboxRefresh,
  filterPendingInboxDisplayItems,
} from "@/lib/task-inbox-summary";

const DASHBOARD_APPROVAL_PAGE_SIZE = 100;
const DASHBOARD_APPROVALS_ROUTE = "/app/approvals";
const DASHBOARD_CURRENCY = "EUR";
const DASHBOARD_PENDING_ROUTE = "/app/pending";
const DASHBOARD_RECONCILIATION_ROUTE = "/app/artifacts/reconciliation";
const DASHBOARD_REPORTS_ROUTE = "/app/artifacts/reports";
// AI 编辑注释：首页中部和底部共享同一套左宽右略窄列宽：
// 左侧承载待办表格和趋势图，右侧承载结构摘要和月末状态，既保持上下对齐，
// 又给右侧财务摘要留出足够宽度，避免金额和标题在较窄面板里互相挤压。
const DASHBOARD_SPLIT_GRID_CLASS_NAME = "grid gap-5 xl:grid-cols-[1.05fr_0.95fr]";
const DASHBOARD_TREND_MONTH_COUNT = 6;

type InboxLoadState =
  | { status: "loading" }
  | { status: "error" }
  | { items: TaskInboxItem[]; status: "ready" };

type ApprovalLoadState =
  | { status: "loading" }
  | { status: "error" }
  | {
      items: ApprovalTicketListItemContract[];
      status: "ready";
      total: number;
    };

type DashboardTranslator = ReturnType<typeof useTranslations>;
type ApprovalAmountBucket = "external_purchase" | "income" | "reimbursement" | "other_expense" | "ignored";
type ApprovalDashboardSummary = {
  expenseAmountMinor: number;
  externalPurchase: { amountMinor: number; count: number };
  incomeAmountMinor: number;
  loadedCount: number;
  reimbursement: { amountMinor: number; count: number };
  totalCount: number;
};
type PendingDashboardSummary = {
  approvals: number;
  reconciliation: number;
  reportGeneration: number;
};
type TrendRow = {
  expenseAmountMinor: number;
  incomeAmountMinor: number;
  label: string;
  periodKey: string;
};
type MonthEndStepTone = "done" | "waiting" | "working";
type MonthEndStep = {
  detail: string;
  href: string;
  label: string;
  status: string;
  tone: MonthEndStepTone;
};

export default function DashboardPage() {
  // AI 编辑注释：首页按“传统财务系统工作台”重排信息层级：
  // 第一屏给管理者看总览金额和申请单规模；中部处理待办与支出结构；
  // 底部补齐趋势和月末状态，避免页面上紧下空。所有金额仍只来自
  // report artifact 或审批 read model，不在前端编造财务事实。
  const locale = useLocale();
  const t = useTranslations("dashboard");
  const [latestArtifact, setLatestArtifact] = useState<ReportArtifactContract | null>(null);
  const [latestArtifactStatus, setLatestArtifactStatus] =
    useState<"loading" | "ready" | "empty" | "error">("loading");
  const [inboxState, setInboxState] = useState<InboxLoadState>({ status: "loading" });
  const [approvalState, setApprovalState] = useState<ApprovalLoadState>({ status: "loading" });

  useEffect(() => {
    let active = true;

    async function loadDashboardData() {
      const [reportsResult, inboxResult, approvalsResult] = await Promise.allSettled([
        fetchReports(),
        fetchTaskInbox("desktop"),
        fetchApprovalTickets({ pageSize: DASHBOARD_APPROVAL_PAGE_SIZE, scope: "all" }),
      ]);

      if (!active) {
        return;
      }

      startTransition(() => {
        if (reportsResult.status === "fulfilled") {
          setLatestArtifact(reportsResult.value.items[0]?.artifact ?? null);
          setLatestArtifactStatus(reportsResult.value.items.length ? "ready" : "empty");
        } else {
          setLatestArtifact(null);
          setLatestArtifactStatus("error");
        }

        if (inboxResult.status === "fulfilled") {
          setInboxState({ items: inboxResult.value.items, status: "ready" });
          // AI 编辑注释：Dashboard 和侧栏都消费同一份 Pending 队列。
          // 页面读取到最新 inbox 后广播刷新事件，避免侧栏徽标仍停留在旧数量。
          dispatchTaskInboxRefresh();
        } else {
          setInboxState({ status: "error" });
        }

        if (approvalsResult.status === "fulfilled") {
          setApprovalState({
            items: approvalsResult.value.items,
            status: "ready",
            total: approvalsResult.value.total,
          });
        } else {
          setApprovalState({ status: "error" });
        }
      });
    }

    void loadDashboardData();
    return () => {
      active = false;
    };
  }, []);

  const inboxItems = inboxState.status === "ready" ? inboxState.items : [];
  const actionableItems = filterPendingInboxDisplayItems(inboxItems);
  const dashboardPendingItems = actionableItems.filter(isDashboardPendingItem);
  const pendingSummary = useMemo(() => buildPendingSummary(actionableItems), [actionableItems]);
  const latestReportSummary = latestArtifact ? buildReportArtifactSummary(latestArtifact) : null;
  const approvalItems = approvalState.status === "ready" ? approvalState.items : [];
  const approvalSummary = useMemo(
    () =>
      approvalState.status === "ready"
        ? buildApprovalDashboardSummary(approvalState.items, approvalState.total)
        : null,
    [approvalState],
  );
  const trendRows = useMemo(() => buildApprovalTrendRows(approvalItems, locale), [approvalItems, locale]);
  const monthEndSteps = useMemo(
    () => buildMonthEndSteps(latestArtifact, latestArtifactStatus, pendingSummary, approvalSummary, t),
    [approvalSummary, latestArtifact, latestArtifactStatus, pendingSummary, t],
  );
  const hasTrendData = trendRows.some(
    (row) => row.incomeAmountMinor > 0 || row.expenseAmountMinor > 0,
  );
  const maxTrendAmountMinor = Math.max(
    1,
    ...trendRows.flatMap((row) => [row.incomeAmountMinor, row.expenseAmountMinor]),
  );

  const financeCards = [
    {
      icon: circleDollarSign,
      label: t("overview.incomeAmount"),
      ringClassName: "border-[#bff3e3] bg-[#e9fbf5] text-[#0f9f7a]",
      value: latestReportSummary
        ? formatMinorCurrency(
            readReportMetricValue(latestReportSummary, "revenue"),
            DASHBOARD_CURRENCY,
            locale,
          )
        : "—",
    },
    {
      icon: trendingDown,
      label: t("overview.expenseAmount"),
      ringClassName: "border-[#fde7bc] bg-[#fff7e6] text-[#d17a00]",
      value: latestReportSummary
        ? formatMinorCurrency(
            readAbsoluteReportMetricValue(latestReportSummary, "expenses"),
            DASHBOARD_CURRENCY,
            locale,
          )
        : "—",
    },
    {
      icon: files,
      label: t("overview.applicationCount"),
      ringClassName: "border-[#c8dcff] bg-[#eef5ff] text-[#246bda]",
      value: approvalSummary ? formatDashboardNumber(approvalSummary.totalCount, locale) : "—",
    },
    {
      icon: trendingUp,
      label: t("overview.applicationIncomeTotal"),
      ringClassName: "border-[#d2f4d8] bg-[#f0fbf2] text-[#18984d]",
      value: approvalSummary
        ? formatMinorCurrency(approvalSummary.incomeAmountMinor, DASHBOARD_CURRENCY, locale)
        : "—",
    },
    {
      icon: receipt,
      label: t("overview.applicationExpenseTotal"),
      ringClassName: "border-[#ffd2dc] bg-[#fff1f4] text-[#d83c61]",
      value: approvalSummary
        ? formatMinorCurrency(approvalSummary.expenseAmountMinor, DASHBOARD_CURRENCY, locale)
        : "—",
    },
  ];

  const pendingCards = [
    {
      count: pendingSummary.approvals,
      href: DASHBOARD_APPROVALS_ROUTE,
      icon: clipboardCheck,
      label: t("pending.approval"),
      ringClassName: "border-[#bfdbfe] bg-[#eff6ff] text-[#1d4ed8]",
    },
    {
      count: pendingSummary.reconciliation,
      href: DASHBOARD_RECONCILIATION_ROUTE,
      icon: refreshCw,
      label: t("pending.reconciliation"),
      ringClassName: "border-[#bbf7d0] bg-[#f0fdf4] text-[#15803d]",
    },
    {
      count: pendingSummary.reportGeneration,
      href: DASHBOARD_REPORTS_ROUTE,
      icon: fileBarChart2,
      label: t("pending.reportGeneration"),
      ringClassName: "border-[#fde68a] bg-[#fffbeb] text-[#b45309]",
    },
  ];

  const expenseBreakdownRows = approvalSummary
    ? [
        {
          amountMinor: approvalSummary.reimbursement.amountMinor,
          barClassName: "bg-[#2f80ed]",
          count: approvalSummary.reimbursement.count,
          icon: receipt,
          label: t("expenseBreakdown.reimbursement"),
        },
        {
          amountMinor: approvalSummary.externalPurchase.amountMinor,
          barClassName: "bg-[#20c7b0]",
          count: approvalSummary.externalPurchase.count,
          icon: wallet,
          label: t("expenseBreakdown.externalPurchase"),
        },
      ]
    : [];
  const maxExpenseAmountMinor = Math.max(
    1,
    ...expenseBreakdownRows.map((row) => row.amountMinor),
  );
  // AI 编辑注释：支出结构参考传统财务系统拆成“类型占比 + 科目排行”。
  // 左侧占比只消费审批 read model 里已有的报销/外购金额；右侧科目排行目前只铺好
  // 可视化骨架，等后端提供真实报销科目字段后再填金额和占比，避免前端编造科目统计。
  const totalExpenseBreakdownAmountMinor = expenseBreakdownRows.reduce(
    (sum, row) => sum + row.amountMinor,
    0,
  );
  const categoryPlaceholders = [
    t("expenseBreakdown.categories.travel"),
    t("expenseBreakdown.categories.meals"),
    t("expenseBreakdown.categories.office"),
    t("expenseBreakdown.categories.transport"),
  ];
  const categoryRankRows = categoryPlaceholders.map((category, index) => ({
    badgeClassName: readExpenseCategoryRankBadgeClassName(index),
    label: category,
    rank: index + 1,
  }));

  return (
    <div className="space-y-5 pb-8">
      <ArtifactCatalogHeader title={t("page.title")} />

      <section className="rounded-[8px] border border-[#dce5f2] bg-white p-6 shadow-[0_14px_34px_rgba(15,23,42,0.06)]">
        <div className="flex flex-col gap-1 md:flex-row md:items-end md:justify-between">
          <div>
            <h2 className="text-[20px] font-extrabold tracking-normal text-[#202b4a]">
              {t("overview.title")}
            </h2>
            <p className="mt-1 text-sm font-semibold text-[#748099]">{t("overview.description")}</p>
          </div>
          <p className="text-xs font-bold text-[#94a0b3]">{t("overview.scope")}</p>
        </div>

        <div className="mt-5 grid gap-4 md:grid-cols-2 xl:grid-cols-5">
          {financeCards.map((card) => (
            <div
              className="min-h-[116px] min-w-0 rounded-[8px] border border-[#e4ebf5] bg-[#fbfdff] p-4"
              key={card.label}
            >
              <div className="flex items-center gap-2">
                <span className={`grid h-9 w-9 place-items-center rounded-[8px] border ${card.ringClassName}`}>
                  <Icon aria-hidden="true" className="h-5 w-5" icon={card.icon} ssr={true} />
                </span>
                <p className="text-sm font-extrabold leading-5 text-[#56657e]">{card.label}</p>
              </div>
              <p className="mt-5 break-words text-right text-[22px] font-extrabold leading-tight tracking-normal text-[#111827] tabular-nums">
                {card.value}
              </p>
            </div>
          ))}
        </div>
      </section>

      <section className={DASHBOARD_SPLIT_GRID_CLASS_NAME}>
        <section className="min-h-[460px] rounded-[8px] border border-[#dce5f2] bg-white p-5 shadow-[0_14px_34px_rgba(15,23,42,0.06)]">
          <DashboardPanelHeader
            actionHref={DASHBOARD_PENDING_ROUTE}
            actionLabel={t("pending.viewDetails")}
            description={t("pending.description")}
            icon={listChecks}
            title={t("pending.title")}
          />

          <div className="mt-5 grid gap-3 md:grid-cols-3">
            {pendingCards.map((card) => (
              <Link
                className={`rounded-[8px] border p-4 transition hover:-translate-y-0.5 hover:shadow-[0_12px_28px_rgba(15,23,42,0.08)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#2f80ed] ${card.ringClassName}`}
                key={card.label}
                to={card.href}
              >
                <div className="flex min-h-[40px] items-start justify-between gap-3">
                  <p className="text-sm font-extrabold leading-5">{card.label}</p>
                  <Icon aria-hidden="true" className="h-5 w-5 shrink-0" icon={card.icon} ssr={true} />
                </div>
                <div className="mt-3 flex items-end justify-between gap-3">
                  <p className="text-[34px] font-extrabold leading-none">
                    {formatDashboardNumber(card.count, locale)}
                  </p>
                  <span className="grid h-7 w-7 shrink-0 place-items-center rounded-full bg-white/70 shadow-[0_6px_14px_rgba(15,23,42,0.08)]">
                    <Icon aria-hidden="true" className="h-4 w-4" icon={arrowRight} ssr={true} />
                  </span>
                </div>
              </Link>
            ))}
          </div>

          <div className="mt-6 overflow-hidden rounded-[8px] border border-[#edf1f7]">
            <div className="grid grid-cols-[1.5fr_0.9fr_0.8fr_auto] gap-3 bg-[#f7f9fc] px-4 py-3 text-xs font-extrabold text-[#76849b]">
              <span>{t("pending.table.item")}</span>
              <span>{t("pending.table.type")}</span>
              <span>{t("pending.table.status")}</span>
              <span>{t("pending.table.action")}</span>
            </div>
            {dashboardPendingItems.length > 0 ? (
              dashboardPendingItems.slice(0, 4).map((item) => (
                <Link
                  className="grid grid-cols-[1.5fr_0.9fr_0.8fr_auto] gap-3 border-t border-[#edf1f7] px-4 py-3 transition hover:bg-[#fbfdff]"
                  key={item.item_id}
                  to={buildTaskInboxHref(item, "desktop")}
                >
                  <span className="min-w-0">
                    <span className="block truncate text-sm font-extrabold text-[#1f2a44]">
                      {item.latest_message ?? item.display_summary}
                    </span>
                    <span className="mt-1 block truncate text-xs font-bold text-[#8b97aa]">
                      {item.deadline_at ? item.deadline_at : item.job_state}
                    </span>
                  </span>
                  <span className="self-center truncate text-sm font-bold text-[#516079]">
                    {formatDashboardJobType(item.job_type, t)}
                  </span>
                  <span className="self-center">
                    <span className="rounded-full bg-[#eef5ff] px-2.5 py-1 text-xs font-extrabold text-[#2563eb]">
                      {formatDashboardToken(item.verification_status)}
                    </span>
                  </span>
                  <span className="self-center text-xs font-extrabold text-[#2f80ed]">{t("open")}</span>
                </Link>
              ))
            ) : (
              <p className="border-t border-[#edf1f7] px-4 py-6 text-sm font-semibold text-[#7b8798]">
                {inboxState.status === "loading" ? t("states.loading") : t("pending.empty")}
              </p>
            )}
          </div>
        </section>

        <section className="min-h-[460px] rounded-[8px] border border-[#dce5f2] bg-white p-5 shadow-[0_14px_34px_rgba(15,23,42,0.06)]">
          <DashboardPanelHeader
            description={t("expenseBreakdown.description")}
            icon={wallet}
            title={t("expenseBreakdown.title")}
          />

          <div className="mt-5 grid gap-4 lg:grid-cols-2">
            {approvalState.status === "loading" ? (
              <p className="rounded-[8px] bg-[#f5f7fb] px-4 py-3 text-sm font-semibold text-[#7b8798] lg:col-span-2">
                {t("states.loading")}
              </p>
            ) : approvalState.status === "error" ? (
              <p className="rounded-[8px] bg-[#fff1f2] px-4 py-3 text-sm font-semibold text-[#be123c] lg:col-span-2">
                {t("states.error")}
              </p>
            ) : (
              <>
                <div className="rounded-[8px] border border-[#e3eaf4] bg-[#fbfdff] p-4 lg:col-span-2">
                  <h3 className="text-sm font-extrabold text-[#1f2a44]">
                    {t("expenseBreakdown.shareTitle")}
                  </h3>
                  <div className="mt-4 grid gap-3 md:grid-cols-2">
                    {expenseBreakdownRows.map((row) => {
                      const width = row.amountMinor > 0
                        ? Math.max(8, Math.round((row.amountMinor / maxExpenseAmountMinor) * 100))
                        : 0;
                      const share = formatDashboardShare(
                        row.amountMinor,
                        totalExpenseBreakdownAmountMinor,
                        locale,
                      );
                      return (
                        <div className="rounded-[8px] border border-[#edf1f7] bg-white p-4" key={row.label}>
                          <div className="flex items-start gap-2">
                            <span className="grid h-8 w-8 shrink-0 place-items-center rounded-[8px] bg-[#f1f5f9] text-[#64748b]">
                              <Icon aria-hidden="true" className="h-4 w-4" icon={row.icon} ssr={true} />
                            </span>
                            <div className="min-w-0">
                              <p className="text-sm font-extrabold text-[#334155]">
                                {row.label}
                              </p>
                              {/* AI 编辑注释：支出类型金额需要支持十亿级显示，因此降低字号、
                              使用等宽数字并允许长金额换行，避免金额挤压标题或撑破卡片。 */}
                              <p className="mt-1 max-w-full break-words text-[17px] font-extrabold leading-snug tracking-normal text-[#1f2a44] tabular-nums">
                                {formatMinorCurrency(row.amountMinor, DASHBOARD_CURRENCY, locale)}
                              </p>
                            </div>
                          </div>
                          <div className="mt-4 h-3 rounded-full bg-[#edf1f7]">
                            <div
                              className={`h-3 rounded-full ${row.amountMinor > 0 ? row.barClassName : "bg-transparent"}`}
                              style={{ width: `${width}%` }}
                            />
                          </div>
                          <div className="mt-3 flex items-center justify-between gap-3 text-xs font-bold text-[#7b8798]">
                            <span>
                              {t("expenseBreakdown.count", {
                                count: formatDashboardNumber(row.count, locale),
                              })}
                            </span>
                            <span>{share}</span>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                  <div className="mt-4 flex justify-center gap-4 text-xs font-bold text-[#728098]">
                    {expenseBreakdownRows.map((row) => (
                      <span className="inline-flex items-center gap-1.5" key={row.label}>
                        <span className={`h-2.5 w-2.5 rounded-sm ${row.amountMinor > 0 ? row.barClassName : "bg-[#d8e0ec]"}`} />
                        {row.label}
                      </span>
                    ))}
                  </div>
                </div>

                <div className="rounded-[8px] border border-[#e3eaf4] bg-[#fbfdff] p-4 lg:col-span-2">
                  <div className="flex items-center justify-between gap-3">
                    <h3 className="text-sm font-extrabold text-[#1f2a44]">
                      {t("expenseBreakdown.rankingTitle")}
                    </h3>
                    <span className="text-xs font-extrabold text-[#9aa3b2]">{t("expenseBreakdown.awaitingField")}</span>
                  </div>
                  <div className="mt-4 grid grid-cols-[1fr_auto_auto] gap-3 border-b border-[#e7edf6] pb-2 text-xs font-extrabold text-[#7b8798]">
                    <span>{t("expenseBreakdown.categoryColumn")}</span>
                    <span>{t("expenseBreakdown.amountColumn")}</span>
                    <span>{t("expenseBreakdown.shareColumn")}</span>
                  </div>
                  <div className="mt-1 divide-y divide-[#edf1f7]">
                    {categoryRankRows.map((row) => (
                      <div className="grid grid-cols-[1fr_auto_auto] items-center gap-3 py-3" key={row.label}>
                        <span className="flex min-w-0 items-center gap-2">
                          <span className={`grid h-6 w-6 shrink-0 place-items-center rounded-full text-xs font-extrabold text-white ${row.badgeClassName}`}>
                            {row.rank}
                          </span>
                          <span className="truncate text-sm font-extrabold text-[#334155]">{row.label}</span>
                        </span>
                        <span className="text-sm font-extrabold text-[#1f2a44]">—</span>
                        <span className="text-sm font-extrabold text-[#7b8798]">—</span>
                      </div>
                    ))}
                  </div>
                </div>
              </>
            )}

          </div>
        </section>
      </section>

      <section className={DASHBOARD_SPLIT_GRID_CLASS_NAME}>
        <section className="min-h-[360px] rounded-[8px] border border-[#dce5f2] bg-white p-5 shadow-[0_14px_34px_rgba(15,23,42,0.06)]">
          <DashboardPanelHeader description={t("trend.description")} icon={trendingUp} title={t("trend.title")} />

          <div className="mt-5 rounded-[8px] border border-[#edf1f7] bg-[#fbfdff] p-4">
            <div className="flex items-center gap-4 text-xs font-bold text-[#728098]">
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2.5 w-2.5 rounded-full bg-[#20c7a6]" />
                {t("trend.income")}
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2.5 w-2.5 rounded-full bg-[#f59e0b]" />
                {t("trend.expense")}
              </span>
            </div>
            <div className="relative mt-4">
              <div
                aria-hidden="true"
                className="absolute inset-x-0 top-0 h-[156px] rounded-[8px]"
                style={{
                  backgroundImage:
                    "linear-gradient(to bottom, #edf1f7 1px, transparent 1px)",
                  backgroundSize: "100% 39px",
                }}
              />
              <div className="relative flex h-[190px] items-end gap-4 border-b border-[#dce5f2] px-2">
                {trendRows.map((row) => (
                  <div className="flex flex-1 flex-col items-center justify-end gap-2" key={row.periodKey}>
                    <div className="flex h-[156px] items-end gap-2">
                      <span
                        className="w-4 rounded-t bg-[#20c7a6]"
                        style={{ height: `${readChartBarHeight(row.incomeAmountMinor, maxTrendAmountMinor)}px` }}
                      />
                      <span
                        className="w-4 rounded-t bg-[#f59e0b]"
                        style={{ height: `${readChartBarHeight(row.expenseAmountMinor, maxTrendAmountMinor)}px` }}
                      />
                    </div>
                    <span className="text-xs font-bold text-[#8793a6]">{row.label}</span>
                  </div>
                ))}
              </div>
              {!hasTrendData ? (
                <p className="mt-3 text-center text-xs font-semibold text-[#7b8798]">{t("trend.empty")}</p>
              ) : null}
            </div>
          </div>
        </section>

        <section className="min-h-[360px] rounded-[8px] border border-[#dce5f2] bg-white p-5 shadow-[0_14px_34px_rgba(15,23,42,0.06)]">
          <DashboardPanelHeader description={t("monthEnd.description")} icon={badgeCheck} title={t("monthEnd.title")} />

          <div className="mt-5 grid gap-3">
            {monthEndSteps.map((step, index) => (
              <Link
                className="grid grid-cols-[auto_1fr_auto] items-start gap-3 rounded-[8px] border border-[#edf1f7] bg-[#fbfdff] px-4 py-3 transition hover:-translate-y-0.5 hover:border-[#d8e4f2] hover:bg-white hover:shadow-[0_12px_28px_rgba(15,23,42,0.08)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#2f80ed]"
                key={step.label}
                to={step.href}
              >
                <span className={`mt-0.5 flex h-7 w-7 items-center justify-center rounded-full text-xs font-extrabold ${readMonthEndToneClassName(step.tone)}`}>
                  {index + 1}
                </span>
                <span>
                  <span className="block text-sm font-extrabold text-[#1f2a44]">{step.label}</span>
                  <span className="mt-1 block text-xs font-semibold text-[#7b8798]">{step.detail}</span>
                </span>
                <span className="flex items-center gap-2">
                  <span className={`rounded-full px-2.5 py-1 text-xs font-extrabold ${readMonthEndBadgeClassName(step.tone)}`}>
                    {step.status}
                  </span>
                  <Icon aria-hidden="true" className="h-4 w-4 text-[#94a3b8]" icon={arrowRight} ssr={true} />
                </span>
              </Link>
            ))}
          </div>
        </section>
      </section>
    </div>
  );
}

function DashboardPanelHeader({
  actionHref,
  actionLabel,
  description,
  icon,
  title,
}: {
  actionHref?: string;
  actionLabel?: string;
  description: string;
  icon: IconifyIcon;
  title: string;
}) {
  // AI 编辑注释：Dashboard 各模块统一用 Iconify/Lucide 图标建立视觉锚点。
  // 这里仅承担展示层装饰，不把图标选择绑定到任何业务状态，避免图标成为状态真相源。
  return (
    <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
      <div>
        <div className="flex items-center gap-2.5">
          <span className="grid h-8 w-8 place-items-center rounded-[8px] border border-[#dce6f4] bg-[#f6f9ff] text-[#2f7cf6]">
            <Icon aria-hidden="true" className="h-[18px] w-[18px]" icon={icon} ssr={true} />
          </span>
          <h2 className="text-[20px] font-extrabold tracking-normal text-[#202b4a]">{title}</h2>
        </div>
        <p className="mt-1 max-w-[680px] text-sm font-semibold leading-6 text-[#748099]">{description}</p>
      </div>
      {actionHref && actionLabel ? (
        <Link
          className="inline-flex h-9 shrink-0 items-center justify-center gap-1.5 rounded-[8px] border border-[#d9e5f6] bg-white px-3 text-xs font-extrabold text-[#246bda] shadow-[0_8px_18px_rgba(47,128,237,0.08)] transition hover:border-[#bcd3f6] hover:bg-[#f6f9ff] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#2f80ed]"
          to={actionHref}
        >
          {actionLabel}
          <Icon aria-hidden="true" className="h-3.5 w-3.5" icon={arrowRight} ssr={true} />
        </Link>
      ) : null}
    </div>
  );
}

function readReportMetricValue(
  summary: ReturnType<typeof buildReportArtifactSummary>,
  key: ReportArtifactSummaryMetricKey,
) {
  return summary.metrics.find((metric) => metric.key === key)?.valueMinor ?? null;
}

function readAbsoluteReportMetricValue(
  summary: ReturnType<typeof buildReportArtifactSummary>,
  key: ReportArtifactSummaryMetricKey,
) {
  const value = readReportMetricValue(summary, key);
  return value == null ? null : Math.abs(value);
}

function buildApprovalDashboardSummary(
  items: ApprovalTicketListItemContract[],
  total: number,
): ApprovalDashboardSummary {
  // AI 编辑注释：审批单金额这里只做 read model 的展示汇总，
  // 用于首页快速了解申请规模；它不是正式财务报表口径，也不会替代后端过账或报表产物。
  const summary: ApprovalDashboardSummary = {
    expenseAmountMinor: 0,
    externalPurchase: { amountMinor: 0, count: 0 },
    incomeAmountMinor: 0,
    loadedCount: items.length,
    reimbursement: { amountMinor: 0, count: 0 },
    totalCount: total,
  };

  for (const item of items) {
    const amountMinor = readApprovalAmountMinor(item);
    const bucket = resolveApprovalAmountBucket(item.ticket.ticket_type);
    if (bucket === "income") {
      summary.incomeAmountMinor += amountMinor;
    } else if (bucket === "reimbursement") {
      summary.expenseAmountMinor += amountMinor;
      summary.reimbursement.amountMinor += amountMinor;
      summary.reimbursement.count += 1;
    } else if (bucket === "external_purchase") {
      summary.expenseAmountMinor += amountMinor;
      summary.externalPurchase.amountMinor += amountMinor;
      summary.externalPurchase.count += 1;
    } else if (bucket === "other_expense") {
      summary.expenseAmountMinor += amountMinor;
    }
  }

  return summary;
}

function buildApprovalTrendRows(items: ApprovalTicketListItemContract[], locale: string): TrendRow[] {
  // AI 编辑注释：趋势图当前基于审批 read model 展示“申请单金额趋势”，
  // 避免在没有连续月度报表 artifact 时伪造经营收支曲线。等后端提供正式 dashboard aggregate
  // 后，这里可以整体替换为后端聚合，不影响页面结构。
  const anchorDate = readLatestApprovalDate(items) ?? new Date();
  const months = Array.from({ length: DASHBOARD_TREND_MONTH_COUNT }, (_, index) => {
    return new Date(anchorDate.getFullYear(), anchorDate.getMonth() - DASHBOARD_TREND_MONTH_COUNT + index + 1, 1);
  });
  const rows = months.map((date) => ({
    expenseAmountMinor: 0,
    incomeAmountMinor: 0,
    label: new Intl.DateTimeFormat(locale, { month: "short" }).format(date),
    periodKey: formatMonthKey(date),
  }));
  const rowsByPeriod = new Map(rows.map((row) => [row.periodKey, row]));

  for (const item of items) {
    const date = readApprovalDate(item);
    if (!date) {
      continue;
    }
    const row = rowsByPeriod.get(formatMonthKey(date));
    if (!row) {
      continue;
    }
    const amountMinor = readApprovalAmountMinor(item);
    const bucket = resolveApprovalAmountBucket(item.ticket.ticket_type);
    if (bucket === "income") {
      row.incomeAmountMinor += amountMinor;
    } else if (bucket === "reimbursement" || bucket === "external_purchase" || bucket === "other_expense") {
      row.expenseAmountMinor += amountMinor;
    }
  }

  return rows;
}

function buildMonthEndSteps(
  latestArtifact: ReportArtifactContract | null,
  latestArtifactStatus: "loading" | "ready" | "empty" | "error",
  pendingSummary: PendingDashboardSummary,
  approvalSummary: ApprovalDashboardSummary | null,
  t: DashboardTranslator,
): MonthEndStep[] {
  const hasApplications = (approvalSummary?.loadedCount ?? 0) > 0;
  const reportGenerated = Boolean(latestArtifact);
  const reportHref = latestArtifact ? `/app/artifacts/reports/${encodeURIComponent(latestArtifact.id)}` : DASHBOARD_REPORTS_ROUTE;
  const finalHref = latestArtifact?.is_finalized ? reportHref : DASHBOARD_REPORTS_ROUTE;
  const reportTone: MonthEndStepTone = reportGenerated
    ? "done"
    : pendingSummary.reportGeneration > 0 || latestArtifactStatus === "loading"
      ? "working"
      : "waiting";

  // AI 编辑注释：Month-End Status 既是首页状态摘要，也是月结流程导航。
  // 每一步只跳到已经存在的正式工作区或 artifact 详情；没有生成/定稿结果时回到报表列表，
  // 不在前端制造不存在的月结对象或临时详情页。
  return [
    {
      detail: reportGenerated
        ? t("monthEnd.sourceReady")
        : hasApplications
          ? t("monthEnd.sourceInProgress")
          : t("monthEnd.sourceWaiting"),
      href: DASHBOARD_APPROVALS_ROUTE,
      label: t("monthEnd.sourceStep"),
      status: reportGenerated || hasApplications ? t("monthEnd.status.working") : t("monthEnd.status.waiting"),
      tone: reportGenerated || hasApplications ? "working" : "waiting",
    },
    {
      detail:
        pendingSummary.reconciliation > 0
          ? t("monthEnd.reconciliationPending", {
              count: pendingSummary.reconciliation,
            })
          : t("monthEnd.reconciliationClear"),
      href: DASHBOARD_RECONCILIATION_ROUTE,
      label: t("monthEnd.reconciliationStep"),
      status: pendingSummary.reconciliation > 0 ? t("monthEnd.status.working") : t("monthEnd.status.done"),
      tone: pendingSummary.reconciliation > 0 ? "working" : "done",
    },
    {
      detail: reportGenerated
        ? t("monthEnd.reportGenerated", { period: latestArtifact?.period_key ?? "" })
        : t("monthEnd.reportWaiting"),
      href: reportHref,
      label: t("monthEnd.reportStep"),
      status: reportGenerated ? t("monthEnd.status.done") : t(`monthEnd.status.${reportTone}`),
      tone: reportTone,
    },
    {
      detail: latestArtifact?.is_finalized ? t("monthEnd.finalized") : t("monthEnd.finalWaiting"),
      href: finalHref,
      label: t("monthEnd.finalStep"),
      status: latestArtifact?.is_finalized ? t("monthEnd.status.done") : t("monthEnd.status.waiting"),
      tone: latestArtifact?.is_finalized ? "done" : "waiting",
    },
  ];
}

function readApprovalAmountMinor(item: ApprovalTicketListItemContract) {
  return Number.isFinite(item.ticket.amount_minor) ? Math.abs(item.ticket.amount_minor) : 0;
}

function readLatestApprovalDate(items: ApprovalTicketListItemContract[]) {
  return items.reduce<Date | null>((latestDate, item) => {
    const date = readApprovalDate(item);
    if (!date) {
      return latestDate;
    }
    if (!latestDate || date.getTime() > latestDate.getTime()) {
      return date;
    }
    return latestDate;
  }, null);
}

function readApprovalDate(item: ApprovalTicketListItemContract) {
  const date = new Date(item.created_at);
  return Number.isNaN(date.getTime()) ? null : date;
}

function resolveApprovalAmountBucket(ticketType: string): ApprovalAmountBucket {
  const normalized = ticketType.toLowerCase().replaceAll("-", "_");
  if (normalized === "revenue" || normalized === "customer_collection") {
    return "income";
  }
  if (normalized === "expense" || normalized === "reimbursement") {
    return "reimbursement";
  }
  if (normalized === "external_service_purchase" || normalized === "vendor_payment") {
    return "external_purchase";
  }
  if (normalized.includes("revenue") || normalized.includes("collection") || normalized.includes("income")) {
    return "income";
  }
  if (normalized.includes("purchase") || normalized.includes("vendor") || normalized.includes("payment")) {
    return "external_purchase";
  }
  if (normalized.includes("expense") || normalized.includes("reimbursement")) {
    return "reimbursement";
  }
  return "ignored";
}

function buildPendingSummary(items: TaskInboxItem[]): PendingDashboardSummary {
  // AI 编辑注释：首页待处理只保留三类：申请单审批、对账、报表生成。
  // 分类基于 Task Inbox 的正式 job_type / ref_type，不再把数据门禁或现金提醒硬塞进首页。
  return items.reduce(
    (summary, item) => {
      if (isApprovalInboxItem(item)) {
        summary.approvals += 1;
      } else if (isReconciliationInboxItem(item)) {
        summary.reconciliation += 1;
      } else if (isReportGenerationInboxItem(item)) {
        summary.reportGeneration += 1;
      }
      return summary;
    },
    { approvals: 0, reconciliation: 0, reportGeneration: 0 },
  );
}

function isDashboardPendingItem(item: TaskInboxItem) {
  return isApprovalInboxItem(item) || isReconciliationInboxItem(item) || isReportGenerationInboxItem(item);
}

function isApprovalInboxItem(item: TaskInboxItem) {
  return item.business_ref_type === "approval_ticket" || item.job_type === "approval";
}

function isReconciliationInboxItem(item: TaskInboxItem) {
  const searchable = [item.business_ref_type, item.job_type, item.next_action ?? ""]
    .join(" ")
    .toLowerCase();
  return searchable.includes("reconciliation");
}

function isReportGenerationInboxItem(item: TaskInboxItem) {
  const searchable = [item.business_ref_type, item.job_type, item.next_action ?? ""]
    .join(" ")
    .toLowerCase();
  return searchable.includes("report_generation")
    || searchable.includes("report")
    || searchable.includes("export_prepare");
}

function formatDashboardNumber(value: number, locale: string) {
  return new Intl.NumberFormat(locale).format(value);
}

function formatDashboardShare(valueMinor: number, totalMinor: number, locale: string) {
  if (totalMinor <= 0) {
    return new Intl.NumberFormat(locale, {
      maximumFractionDigits: 1,
      style: "percent",
    }).format(0);
  }
  return new Intl.NumberFormat(locale, {
    maximumFractionDigits: 1,
    style: "percent",
  }).format(valueMinor / totalMinor);
}

function formatDashboardToken(value: string) {
  return value.replaceAll("_", " ").replaceAll("-", " ");
}

function formatDashboardJobType(jobType: string, t: DashboardTranslator) {
  switch (jobType) {
    case "approval":
      return t("pending.approval");
    case "export_prepare":
    case "report_generation":
      return t("pending.reportGeneration");
    case "reconciliation":
      return t("pending.reconciliation");
    default:
      return formatDashboardToken(jobType);
  }
}

function formatMonthKey(date: Date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
}

function readChartBarHeight(amountMinor: number, maxAmountMinor: number) {
  if (amountMinor <= 0) {
    return 4;
  }
  return Math.max(10, Math.round((amountMinor / maxAmountMinor) * 128));
}

function readMonthEndToneClassName(tone: MonthEndStepTone) {
  if (tone === "done") {
    return "bg-[#e9fbf1] text-[#168a48]";
  }
  if (tone === "working") {
    return "bg-[#eef5ff] text-[#2563eb]";
  }
  return "bg-[#f3f6fa] text-[#8b97aa]";
}

function readMonthEndBadgeClassName(tone: MonthEndStepTone) {
  if (tone === "done") {
    return "bg-[#e9fbf1] text-[#168a48]";
  }
  if (tone === "working") {
    return "bg-[#eef5ff] text-[#2563eb]";
  }
  return "bg-[#f3f6fa] text-[#8b97aa]";
}

function readExpenseCategoryRankBadgeClassName(index: number) {
  if (index === 0) {
    return "bg-[#f5b83b]";
  }
  if (index === 1) {
    return "bg-[#2f80ed]";
  }
  if (index === 2) {
    return "bg-[#7c83ee]";
  }
  return "bg-[#94a3b8]";
}
