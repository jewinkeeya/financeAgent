"use client";

import { Link, useSearchParams } from "react-router-dom";
import { useEffect, useRef, useState, type ChangeEvent, type CSSProperties } from "react";
import { Button } from "@keeya/ui";
import type {
  PcgCategoryListItemContract,
  TransactionListItemContract,
  TransactionListResponseContract,
} from "@keeya/contracts";

import { useAuth } from "@/auth/auth-provider";
import { ArtifactCatalogHeader } from "@/components/workspace/artifact-catalog-header";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import {
  fetchPcgCategories,
  fetchTransactions,
  type TransactionListFilters,
} from "@/lib/transactions-api";
import {
  buildCategoryLookup,
  buildTransactionFiltersForPreset,
  buildTransactionOverviewMetrics,
  buildTransactionReconciliationPresentation,
  formatTransactionAmount,
  formatTransactionListDate,
  formatTransactionStatusLabel,
  TRANSACTION_RANGE_PRESETS,
  type TransactionOverviewMetric,
  type TransactionRangePreset,
  type TransactionReconciliationPresentation,
} from "@/lib/transactions-display";
import { useUploadTaskFlow } from "@/lib/upload-task-flow";
import { UploadTaskStatusPanel } from "@/lib/upload-task-status-panel";

const BANK_STATEMENT_ACCEPT = ".csv,.ofx,.pdf,text/csv,application/csv,application/ofx,application/x-ofx,application/pdf";
const CLASSIFICATION_QUEUE_STATUS = "pending";
const ALLOCATION_QUEUE_STATUS = "Partial_Match";
const RECONCILIATION_QUEUE_STATUS = "Missing_Approval";
const SUMMARY_CARD_TONE_CLASS_NAMES: Record<TransactionOverviewMetric["tone"], string> = {
  negative: "text-[#eb5a43]",
  neutral: "text-[color:var(--ink)]",
  positive: "text-[#65a537]",
};
const TRANSACTION_SURFACE_CLASS_NAME =
  "border border-[#ebe2d5] bg-white/[0.9] shadow-[0_20px_48px_rgba(15,23,42,0.05)] backdrop-blur-[6px]";
const SKELETON_BLOCK_CLASS_NAME = "animate-pulse rounded-[8px] bg-[#efe8dc]";
// AI 编辑注释：台账表头在桌面端需要跟随内部滚动区保持 sticky，
// 这里把表头单元格样式抽成常量，确保六列的吸顶层级、底色和边框保持一致，
// 避免某一列遗漏 sticky 或背景后出现滚动穿透、层级错乱的问题。
const LEDGER_HEADER_CELL_CLASS_NAME =
  "sticky top-0 z-10 border-b border-[#ece5d9] bg-[#f6f2e9]/92 px-5 py-3 text-[13px] font-semibold text-[#7d7469]";

export default function TransactionsPage() {
  const { authContext, status: authStatus } = useAuth();
  const locale = useLocale();
  const t = useTranslations("artifacts.transactions");
  const statementInputRef = useRef<HTMLInputElement>(null);
  const [searchParams] = useSearchParams();
  const requestedClassificationStatus =
    searchParams.get("classification_status") === CLASSIFICATION_QUEUE_STATUS
      ? CLASSIFICATION_QUEUE_STATUS
      : null;
  const requestedReconciliationStatus = resolveRequestedReconciliationStatus(searchParams);

  const [filters, setFilters] = useState<TransactionListFilters>(() => buildInitialTransactionFilters(searchParams));
  const [snapshot, setSnapshot] = useState<TransactionListResponseContract | null>(null);
  const [pcgCatalog, setPcgCatalog] = useState<PcgCategoryListItemContract[]>([]);
  const [selectedRangePreset, setSelectedRangePreset] = useState<Exclude<TransactionRangePreset, "custom">>("all");
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const statementUpload = useUploadTaskFlow({
    authContext,
    locale,
    taskKind: "bank_statement",
  });
  const isStatementBusy = statementUpload.state.phase === "uploading" || statementUpload.state.phase === "submitting";
  const shouldShowUploadStatus = statementUpload.state.phase !== "idle";
  const totalPages = Math.max(1, Math.ceil((snapshot?.total ?? 0) / filters.page_size));
  const isInitialLoading = isLoading && !snapshot;
  const summaryMetrics = buildTransactionOverviewMetrics(snapshot?.items ?? [], locale, t);
  const skeleton = isInitialLoading ? renderTransactionsPageSkeleton() : null;
  const categoryLookup = buildCategoryLookup(pcgCatalog);

  useEffect(() => {
    // AI 编辑注释：Transactions 页面只承接银行流水台账自身的筛选态。
    // 独立 Reconciliation 入口已改为 approval_transaction_matches 工作台；
    // 这里保留 URL filter 只是服务交易页内部跳转和旧书签，不再改变页面主标题语义。
    setFilters((currentFilters) => {
      if (
        (currentFilters.classification_status ?? null) === requestedClassificationStatus
        && (currentFilters.reconciliation_status ?? null) === requestedReconciliationStatus
      ) {
        return currentFilters;
      }

      const baseFilters = buildTransactionFiltersForPreset("all");
      if (requestedClassificationStatus) {
        return {
          ...baseFilters,
          classification_status: requestedClassificationStatus,
        };
      }
      return requestedReconciliationStatus
        ? {
            ...baseFilters,
            reconciliation_status: requestedReconciliationStatus,
          }
        : baseFilters;
    });
    setSelectedRangePreset("all");
  }, [requestedClassificationStatus, requestedReconciliationStatus]);

  useEffect(() => {
    let active = true;

    async function loadSnapshot() {
      // AI 编辑注释：交易列表页的汇总卡、表格、分页都必须来自同一份交易列表 API
      // 快照，避免页面在浏览器本地再拼一套“视觉上像列表、语义上却不是同一批数据”的派生状态。
      setIsLoading(true);

      try {
        const nextSnapshot = await fetchTransactions(filters);
        if (!active) {
          return;
        }
        setSnapshot(nextSnapshot);
        setError(null);
      } catch (loadError) {
        if (!active) {
          return;
        }
        setError(getErrorMessage(loadError, t("emptyList")));
      } finally {
        if (active) {
          setIsLoading(false);
        }
      }
    }

    void loadSnapshot();

    return () => {
      active = false;
    };
  }, [filters, t]);

  useEffect(() => {
    let active = true;

    async function loadPcgCatalog() {
      // AI 编辑注释：列表页这次需要显示真实科目标签、颜色和“是否要求凭证”，
      // 所以补拉 PCG 目录作为展示元数据；目录读取失败时只回退成编码显示，不伪造分类文案。
      try {
        const nextCatalog = await fetchPcgCategories(locale);
        if (!active) {
          return;
        }
        setPcgCatalog(nextCatalog.items);
      } catch {
        if (active) {
          setPcgCatalog([]);
        }
      }
    }

    void loadPcgCatalog();

    return () => {
      active = false;
    };
  }, [locale]);

  function handleStatementFileChange(event: ChangeEvent<HTMLInputElement>) {
    const file = event.currentTarget.files?.[0];
    event.currentTarget.value = "";
    if (!file) {
      return;
    }

    // AI 编辑注释：导入 records 按钮只负责把原始银行流水文件送进统一上传/建任务链路；
    // 页面本身不读取文件内容，也不在浏览器执行解析，保持“展示层”和“录入真相层”边界清晰。
    void statementUpload.startUploadTask(file);
  }

  function handleRangePresetChange(preset: Exclude<TransactionRangePreset, "custom">) {
    const nextRangeFilters = buildTransactionFiltersForPreset(preset);
    setSelectedRangePreset(preset);
    setFilters((currentFilters) => ({
      ...currentFilters,
      page: 1,
      period_from: nextRangeFilters.period_from,
      period_to: nextRangeFilters.period_to,
    }));
  }

  function handlePageChange(nextPage: number) {
    setFilters((currentFilters) => ({
      ...currentFilters,
      page: nextPage,
    }));
  }

  function handleManualQueueChange(queue: "all" | "allocation" | "classification" | "reconciliation") {
    // AI 编辑注释：三类人工待办只是交易列表 API 的查询态，
    // 页面不新建 parallel queue，也不在浏览器本地过滤当前页数据，避免待办数量和后端真相脱节。
    const baseFilters = buildTransactionFiltersForPreset("all");
    setSelectedRangePreset("all");
    if (queue === "classification") {
      setFilters({
        ...baseFilters,
        classification_status: CLASSIFICATION_QUEUE_STATUS,
      });
      return;
    }
    if (queue === "reconciliation") {
      setFilters({
        ...baseFilters,
        reconciliation_status: RECONCILIATION_QUEUE_STATUS,
      });
      return;
    }
    if (queue === "allocation") {
      setFilters({
        ...baseFilters,
        reconciliation_status: ALLOCATION_QUEUE_STATUS,
      });
      return;
    }
    setFilters(baseFilters);
  }

  // AI 编辑注释：Transactions 第一屏的筛选、KPI 和台账是同一组工作区，
  // 相关区块统一使用 16px 垂直间距，避免 16px / 20px 混用造成节奏不齐。
  return (
    <div className="flex flex-col gap-4 lg:min-h-[calc(100vh-56px)]">
      <ArtifactCatalogHeader
        actions={(
          <>
            <input
              accept={BANK_STATEMENT_ACCEPT}
              aria-label={t("upload.fileInputLabel")}
              className="hidden"
              onChange={handleStatementFileChange}
              ref={statementInputRef}
              type="file"
            />
            {/* AI 编辑注释：流水列表页的主动作现在和其他 artifacts 列表页统一挂在标题右侧，
                这样用户进入页面时会先看到“标题 + 主动作”的标准工作台骨架，
                而时间范围切换继续留在下一行，避免再把动作按钮和筛选胶囊混成一组。 */}
            <Button
              className="min-h-8 px-4 text-[13px]"
              disabled={authStatus !== "authenticated" || isStatementBusy}
              onClick={() => statementInputRef.current?.click()}
              size="sm"
              type="button"
              variant="toolbarAction"
            >
              {isStatementBusy ? t("upload.uploadingAction") : t("importRecords")}
            </Button>
          </>
        )}
        filters={TRANSACTION_RANGE_PRESETS.map((preset) => {
          const isActive = selectedRangePreset === preset;
          return (
            <Button
              className="min-h-8 px-3.5 text-[13px]"
              key={preset}
              onClick={() => handleRangePresetChange(preset)}
              size="sm"
              type="button"
              variant={isActive ? "toolbarActive" : "toolbar"}
            >
              {t(
                preset === "all"
                  ? "rangeAll"
                  : preset === "this_month"
                    ? "rangeThisMonth"
                    : preset === "last_month"
                      ? "rangeLastMonth"
                      : "rangeThisQuarter",
              )}
            </Button>
          );
        })}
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
              {t("common.retry")}
            </Button>
          </div>
        </section>
      ) : null}

      <div className="flex flex-col gap-4 lg:flex-1 lg:min-h-0">
        {shouldShowUploadStatus ? <UploadTaskStatusPanel state={statementUpload.state} t={t} /> : null}

        <section className="flex flex-wrap gap-2">
          {([
            {
              key: "all",
              label: t("allStatuses"),
              selected: !filters.classification_status && !filters.reconciliation_status,
            },
            {
              key: "classification",
              label: `${t("classificationDetail")} · ${formatTransactionStatusLabel(CLASSIFICATION_QUEUE_STATUS)}`,
              selected: filters.classification_status === CLASSIFICATION_QUEUE_STATUS,
            },
            {
              key: "reconciliation",
              label: `${t("reconciliation")} · ${formatTransactionStatusLabel(RECONCILIATION_QUEUE_STATUS)}`,
              selected: filters.reconciliation_status === RECONCILIATION_QUEUE_STATUS,
            },
            {
              key: "allocation",
              label: `${t("amount")} · ${formatTransactionStatusLabel(ALLOCATION_QUEUE_STATUS)}`,
              selected: filters.reconciliation_status === ALLOCATION_QUEUE_STATUS,
            },
          ] as const).map((queue) => (
            <Button
              className="min-h-8 px-3.5 text-[13px]"
              key={queue.key}
              onClick={() => handleManualQueueChange(queue.key)}
              size="sm"
              type="button"
              variant={queue.selected ? "toolbarActive" : "toolbar"}
            >
              {queue.label}
            </Button>
          ))}
        </section>

        {/* transactions-page-summary-section */}
        <section className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
          {isInitialLoading
            ? skeleton?.summary ?? null
            : summaryMetrics.map((metric) => <TransactionSummaryCard key={metric.key} metric={metric} />)}
        </section>

        {/* transactions-ledger-panel-section */}
        <section className={`overflow-hidden rounded-[8px] lg:flex lg:flex-1 lg:min-h-0 lg:flex-col ${TRANSACTION_SURFACE_CLASS_NAME}`}>
          {isInitialLoading ? (
            skeleton?.ledger ?? null
          ) : (
            <>
              {/* AI 编辑注释：台账表这次直接对齐参考图，固定为“日期 / 描述 / 金额 / 分类 / 对账 / 操作”六列。
                  即使当前没有任何交易数据，也必须保留表头与表格框架，只把空状态放进 `tbody`。
                  桌面端额外把卡片改成“中部滚动工作区”，让表头与分页在同一视野里始终可见。 */}
              {/* transactions-ledger-scroll-region */}
              <div className="overflow-x-auto lg:flex-1 lg:min-h-0 lg:overflow-y-auto">
                <table className="w-full min-w-[1040px] text-left lg:h-full">
                  <thead>
                    <tr>
                      <th className={LEDGER_HEADER_CELL_CLASS_NAME}>{t("date")}</th>
                      <th className={LEDGER_HEADER_CELL_CLASS_NAME}>{t("columnDescription")}</th>
                      <th className={`${LEDGER_HEADER_CELL_CLASS_NAME} text-right`}>{t("amount")}</th>
                      <th className={LEDGER_HEADER_CELL_CLASS_NAME}>{t("columnCategory")}</th>
                      <th className={LEDGER_HEADER_CELL_CLASS_NAME}>{t("columnReconciliation")}</th>
                      <th className={`${LEDGER_HEADER_CELL_CLASS_NAME} text-right`}>{t("columnAction")}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#f1ebe2] lg:h-full">
                    {snapshot?.items.length ? (
                      snapshot.items.map((row) => {
                        const category = row.pcg_code ? categoryLookup.get(row.pcg_code) ?? null : null;
                        const reconciliationPresentation = buildTransactionReconciliationPresentation(row);

                        return (
                          <tr className="transition hover:bg-[#fcfaf5]/70" key={row.id}>
                            {/* AI 编辑注释：台账主体是重复扫读区域，单元格统一收敛到 20px 横向、
                                16px 纵向内边距，避免旧版 24px/20px 内边距把每行撑成展示卡片。 */}
                            <td className="px-5 py-4 align-middle">
                              <p className="whitespace-nowrap text-[16px] font-bold text-[color:var(--ink)]">
                                {formatTransactionListDate(row.booked_at)}
                              </p>
                            </td>
                            <td className="px-5 py-4 align-middle">
                              <Link
                                className="text-[16px] font-extrabold leading-6 text-[color:var(--ink)] transition hover:text-[color:var(--accent)]"
                                to={`/app/artifacts/transactions/${row.id}`}
                              >
                                {buildTransactionTitle(row)}
                              </Link>
                              <p className="mt-1 text-[14px] font-medium text-[#8c8376]">
                                {buildTransactionSubtitle(row)}
                              </p>
                            </td>
                            <td className="px-5 py-4 text-right align-middle">
                              <p
                                className={
                                  row.amount_minor < 0
                                    ? "text-[16px] font-extrabold tracking-normal text-[#eb5a43]"
                                    : "text-[16px] font-extrabold tracking-normal text-[#2ca44f]"
                                }
                              >
                                {formatTransactionAmount(row.amount_minor, row.currency, locale)}
                              </p>
                            </td>
                            <td className="px-5 py-4 align-middle">
                              <CategoryPill
                                category={category}
                                pcgCode={row.pcg_code}
                                uncategorizedLabel={t("categoryUncategorized")}
                              />
                            </td>
                            <td className="px-5 py-4 align-middle">
                              <ReconciliationIndicator presentation={reconciliationPresentation} t={t} />
                            </td>
                            <td className="px-5 py-4 text-right align-middle">
                              <Button
                                asChild
                                className="min-h-8 px-3.5 text-[13px]"
                                size="sm"
                                variant="toolbarAction"
                              >
                                <Link to={`/app/artifacts/transactions/${row.id}`}>
                                  {getReconciliationActionLabel(reconciliationPresentation, t)}
                                </Link>
                              </Button>
                            </td>
                          </tr>
                        );
                      })
                    ) : (
                      <tr className="lg:h-full">
                        <td className="px-5 py-4 text-center align-middle lg:h-full" colSpan={6}>
                          <p className="text-base font-medium text-[#8c8376]">{t("emptyList")}</p>
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>

              {/* transactions-ledger-pagination-footer */}
              <div className="shrink-0 border-t border-[#efe8dc] bg-white/[0.94] px-5 py-4">
                {/* AI 编辑注释：分页栏固定在台账卡片底部，不跟随行内容一起滚走。
                    这能让用户在长列表里始终知道当前页位置，并继续保留财务台账需要的明确分页语义。 */}
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <p className="text-sm font-medium text-[#8c8376]">
                    {t("pageSummary", { current: filters.page, total: totalPages })}
                  </p>
                  <div className="flex gap-2.5">
                    <Button
                      className="min-h-8 px-3.5 text-[13px]"
                      disabled={filters.page <= 1}
                      onClick={() => handlePageChange(filters.page - 1)}
                      size="sm"
                      type="button"
                      variant="toolbarAction"
                    >
                      {t("previousPage")}
                    </Button>
                    <Button
                      className="min-h-8 px-3.5 text-[13px]"
                      disabled={filters.page >= totalPages}
                      onClick={() => handlePageChange(filters.page + 1)}
                      size="sm"
                      type="button"
                      variant="toolbarAction"
                    >
                      {t("nextPage")}
                    </Button>
                  </div>
                </div>
              </div>
            </>
          )}
        </section>

      </div>
    </div>
  );
}

function buildInitialTransactionFilters(searchParams: URLSearchParams): TransactionListFilters {
  const baseFilters = buildTransactionFiltersForPreset("all");
  const classificationStatus = searchParams.get("classification_status");
  if (classificationStatus === CLASSIFICATION_QUEUE_STATUS) {
    return {
      ...baseFilters,
      classification_status: CLASSIFICATION_QUEUE_STATUS,
    };
  }
  const reconciliationStatus = searchParams.get("reconciliation_status");
  if (
    reconciliationStatus === RECONCILIATION_QUEUE_STATUS
    || reconciliationStatus === ALLOCATION_QUEUE_STATUS
  ) {
    return {
      ...baseFilters,
      reconciliation_status: reconciliationStatus,
    };
  }

  return baseFilters;
}

function resolveRequestedReconciliationStatus(searchParams: URLSearchParams) {
  const reconciliationStatus = searchParams.get("reconciliation_status");
  if (
    reconciliationStatus === RECONCILIATION_QUEUE_STATUS
    || reconciliationStatus === ALLOCATION_QUEUE_STATUS
  ) {
    return reconciliationStatus;
  }
  return null;
}

function TransactionSummaryCard({ metric }: { metric: TransactionOverviewMetric }) {
  return (
    <article className={`rounded-[8px] px-5 py-4 ${TRANSACTION_SURFACE_CLASS_NAME}`}>
      {/* AI 编辑注释：汇总卡片只承接“当前页可见交易”的轻量快照；
          标题固定为 16px，金额固定为 24px，按用户指定的紧凑比例展示；
          数值使用右对齐和 tabular numerals，让收入、支出、净额和笔数共享右侧扫描线，
          同时继续保留 locale formatter 输出的币种位置，不在页面层改写欧元格式。 */}
      <p className="text-[16px] font-semibold text-[#6d6457]">{metric.label}</p>
      <p
        className={`mt-3 text-right text-[24px] font-extrabold tabular-nums tracking-normal ${SUMMARY_CARD_TONE_CLASS_NAMES[metric.tone]}`}
      >
        {metric.value}
      </p>
    </article>
  );
}

function CategoryPill({
  category,
  pcgCode,
  uncategorizedLabel,
}: {
  category: PcgCategoryListItemContract | null;
  pcgCode: string | null | undefined;
  uncategorizedLabel: string;
}) {
  const toneStyle = buildCategoryPillStyle(category);
  // AI 编辑注释：Category 列只呈现“分类标签”本身；自动分类置信度、待复核、
  // 手工修正等流程状态不再混入这里，避免用户把状态点误解成分类内容。
  const categoryLabel = category ? `${category.display_name} (${category.pcg_code})` : pcgCode ?? uncategorizedLabel;

  return (
    <span
      className="inline-flex items-center gap-2 rounded-full border px-2.5 py-1 text-[14px] font-semibold"
      style={toneStyle}
    >
      {category?.icon ? <span aria-hidden="true">{category.icon}</span> : null}
      <span>{categoryLabel}</span>
    </span>
  );
}

function ReconciliationIndicator({
  presentation,
  t,
}: {
  presentation: TransactionReconciliationPresentation;
  t: ReturnType<typeof useTranslations>;
}) {
  const toneClassName = RECONCILIATION_TONE_CLASS_NAMES[presentation.tone];
  const detailParts = [
    presentation.confidenceValue ? t("confidence", { value: presentation.confidenceValue }) : null,
    presentation.candidateCount && presentation.candidateCount > 1
      ? `${presentation.candidateCount} ${t("candidate")}`
      : null,
    presentation.sourceLabel,
  ].filter((value): value is string => Boolean(value));

  return (
    <div className="flex min-w-[180px] items-center gap-2.5">
      {/* AI 编辑注释：对账列的圆标只表示完成度/待确认风险，
          不再表达“是否有附件”；附件证据仍在审批单与详情页链路里查看。 */}
      <span
        aria-hidden="true"
        className={`inline-flex h-7 w-7 items-center justify-center rounded-full text-sm font-extrabold ${toneClassName.icon}`}
      >
        <span className="h-2.5 w-2.5 rounded-full bg-current" />
      </span>
      <span className="min-w-0">
        <span className={`block text-[14px] font-extrabold leading-5 ${toneClassName.text}`}>
          {presentation.label}
        </span>
        {detailParts.length ? (
          <span className="block truncate text-[12px] font-semibold leading-4 text-[#8c8376]">
            {detailParts.join(" · ")}
          </span>
        ) : null}
      </span>
    </div>
  );
}

function getReconciliationActionLabel(
  presentation: TransactionReconciliationPresentation,
  t: ReturnType<typeof useTranslations>,
) {
  if (presentation.action === "review") {
    return t("review");
  }
  if (presentation.action === "confirm") {
    return t("confirm");
  }
  return t("openDetail");
}

const RECONCILIATION_TONE_CLASS_NAMES: Record<
  TransactionReconciliationPresentation["tone"],
  { icon: string; text: string }
> = {
  danger: {
    icon: "bg-rose-100 text-rose-600",
    text: "text-rose-700",
  },
  neutral: {
    icon: "bg-stone-100 text-stone-500",
    text: "text-[#6d6457]",
  },
  success: {
    icon: "bg-emerald-100 text-emerald-700",
    text: "text-emerald-700",
  },
  warning: {
    icon: "bg-amber-100 text-amber-600",
    text: "text-amber-700",
  },
};

function renderTransactionsPageSkeleton() {
  // AI 编辑注释：首屏骨架必须和最终页面共用同一布局语义，
  // 用户一打开页面就能先看到“工具条下方是汇总卡，再下面是台账表”的结构，不再经历整页空白等待。
  return {
    summary: Array.from({ length: 4 }, (_, index) => (
      <article className={`rounded-[8px] px-5 py-4 ${TRANSACTION_SURFACE_CLASS_NAME}`} key={`summary-skeleton-${index}`}>
        <div className={`${SKELETON_BLOCK_CLASS_NAME} h-4 w-24`} />
        <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-4 h-10 w-36`} />
      </article>
    )),
    ledger: (
      <div className="lg:flex lg:flex-1 lg:min-h-0 lg:flex-col">
        <div className="lg:flex-1 lg:min-h-0 lg:overflow-y-auto">
          <div className="border-b border-[#ece5d9] bg-[#f6f2e9]/92 px-5 py-3">
            <div className="grid grid-cols-[100px_minmax(0,1.6fr)_150px_220px_220px_120px] gap-4">
              {Array.from({ length: 6 }, (_, index) => (
                <div className={`${SKELETON_BLOCK_CLASS_NAME} h-4 w-full`} key={`ledger-head-skeleton-${index}`} />
              ))}
            </div>
          </div>

          <div className="divide-y divide-[#f1ebe2]">
            {Array.from({ length: 5 }, (_, rowIndex) => (
              <div className="grid grid-cols-[100px_minmax(0,1.6fr)_150px_220px_220px_120px] gap-4 px-5 py-4" key={`ledger-row-skeleton-${rowIndex}`}>
                <div className={`${SKELETON_BLOCK_CLASS_NAME} h-7 w-12`} />
                <div>
                  <div className={`${SKELETON_BLOCK_CLASS_NAME} h-6 w-60`} />
                  <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-2 h-4 w-36`} />
                </div>
                <div className={`${SKELETON_BLOCK_CLASS_NAME} h-6 w-24 justify-self-end`} />
                <div className={`${SKELETON_BLOCK_CLASS_NAME} h-8 w-36`} />
                <div className={`${SKELETON_BLOCK_CLASS_NAME} h-9 w-40`} />
                <div className={`${SKELETON_BLOCK_CLASS_NAME} h-9 w-20 justify-self-end`} />
              </div>
            ))}
          </div>
        </div>

        <div className="shrink-0 border-t border-[#efe8dc] px-5 py-4">
          <div className="flex items-center justify-between">
            <div className={`${SKELETON_BLOCK_CLASS_NAME} h-4 w-24`} />
            <div className="flex gap-2">
              <div className={`${SKELETON_BLOCK_CLASS_NAME} h-9 w-24`} />
              <div className={`${SKELETON_BLOCK_CLASS_NAME} h-9 w-24`} />
            </div>
          </div>
        </div>
      </div>
    ),
  };
}

function buildTransactionTitle(row: TransactionListItemContract) {
  return row.description ?? row.counterparty_name ?? row.id;
}

function buildTransactionSubtitle(row: TransactionListItemContract) {
  const sourceValues = [row.counterparty_name, row.bank_reference].filter(
    (value): value is string => Boolean(value),
  );
  const uniqueValues = sourceValues.filter(
    (value, index) => sourceValues.indexOf(value) === index && value !== row.description,
  );
  return uniqueValues.join(" · ") || row.id;
}

function buildCategoryPillStyle(category: PcgCategoryListItemContract | null): CSSProperties {
  const resolvedColor = normalizeHexColor(category?.color);
  if (!resolvedColor) {
    return {
      backgroundColor: "#eef4ff",
      borderColor: "#d7e3fb",
      color: "#496b9d",
    };
  }

  return {
    backgroundColor: `${resolvedColor}18`,
    borderColor: `${resolvedColor}30`,
    color: resolvedColor,
  };
}

function normalizeHexColor(color: string | null | undefined) {
  const trimmedColor = color?.trim();
  if (!trimmedColor) {
    return null;
  }
  if (/^#[0-9a-fA-F]{6}$/.test(trimmedColor)) {
    return trimmedColor;
  }
  if (/^#[0-9a-fA-F]{3}$/.test(trimmedColor)) {
    return `#${trimmedColor[1]}${trimmedColor[1]}${trimmedColor[2]}${trimmedColor[2]}${trimmedColor[3]}${trimmedColor[3]}`;
  }
  return null;
}

function getErrorMessage(error: unknown, fallback: string) {
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
}
