"use client";

import { useEffect, useState } from "react";
import { Button, ConfirmationDialog } from "@keeya/ui";
import type {
  ReportArtifactContract,
  ReportArtifactListResponseContract,
  ReportExportFileContract,
} from "@keeya/contracts";

import { ArtifactCatalogHeader } from "@/components/workspace/artifact-catalog-header";
import { ReportsListRow } from "@/components/workspace/reports-list-card";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import {
  DEFAULT_REPORTS_PAGE_SIZE,
  archiveReportArtifact,
  downloadReportExportFile,
  fetchReports,
  hasReportExportFileDownloadUrl,
  prepareReportExportNow,
} from "@/lib/reports-api";
import type { ReportCatalogMetricKey } from "@/lib/reports-display";

type ReportCatalogFilter = "all" | "pnl" | "bilan" | "cash_flow";
type ReportListQueryState = {
  catalogFilter: ReportCatalogFilter;
  page: number;
  pageSize: number;
};
type PaginationNoticeState = {
  message: string;
  target: "previous" | "next";
};

const REPORT_CATALOG_FILTERS: ReportCatalogFilter[] = ["all", "pnl", "cash_flow", "bilan"];
const REPORT_SKELETON_BLOCK_CLASS_NAME = "animate-pulse rounded-[8px] bg-[#ede7da]";
const PAGINATION_NOTICE_CLASS_NAME =
  "pointer-events-none absolute bottom-full left-1/2 z-10 mb-2 -translate-x-1/2 whitespace-nowrap rounded-[8px] border border-amber-200 bg-white px-3 py-2 text-xs font-bold text-amber-700 shadow-[0_12px_24px_rgba(146,92,18,0.16)]";

export default function ReportsPage() {
  const locale = useLocale();
  const t = useTranslations("artifacts.reports");
  const metricLabels: Record<ReportCatalogMetricKey, string> = {
    difference: t("difference"),
    expenses: t("expenses"),
    net_result: t("netResult"),
    revenue: t("revenue"),
    total_assets: t("totalAssets"),
  };

  const [artifacts, setArtifacts] = useState<ReportArtifactListResponseContract | null>(null);
  const [listQuery, setListQuery] = useState<ReportListQueryState>({
    catalogFilter: "all",
    page: 1,
    pageSize: DEFAULT_REPORTS_PAGE_SIZE,
  });
  const [deletingArtifactId, setDeletingArtifactId] = useState<string | null>(null);
  const [downloadingExportId, setDownloadingExportId] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [paginationNotice, setPaginationNotice] = useState<PaginationNoticeState | null>(null);
  const [pendingArchiveArtifact, setPendingArchiveArtifact] = useState<ReportArtifactContract | null>(null);
  const totalPages = Math.max(1, Math.ceil((artifacts?.total ?? 0) / listQuery.pageSize));
  const visibleItems = artifacts?.items ?? [];

  useEffect(() => {
    let active = true;

    async function loadArtifacts() {
      // AI 编辑注释：页面主结构现在必须在首次渲染时稳定出现，
      // 所以后端请求只负责填充“下面的报表列表区域”，而不再驱动标题、tabs 或工具栏的显隐。
      setIsLoading(true);

      try {
        const nextArtifacts = await fetchReports({
          page: listQuery.page,
          pageSize: listQuery.pageSize,
          reportType: listQuery.catalogFilter,
        });
        if (!active) {
          return;
        }

        setArtifacts(nextArtifacts);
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

    void loadArtifacts();

    return () => {
      active = false;
    };
  }, [listQuery, t]);

  async function refreshReports(query: ReportListQueryState = listQuery) {
    const nextArtifacts = await fetchReports({
      page: query.page,
      pageSize: query.pageSize,
      reportType: query.catalogFilter,
    });
    setArtifacts(nextArtifacts);
  }

  function handleCatalogFilterChange(nextFilter: ReportCatalogFilter) {
    // 分类切换要回到第一页并重新请求后端，不能只裁剪当前页数据。
    setPaginationNotice(null);
    setListQuery((currentQuery) => ({
      ...currentQuery,
      catalogFilter: nextFilter,
      page: 1,
    }));
  }

  function handlePageChange(nextPage: number) {
    if (nextPage < 1) {
      setPaginationNotice({
        message: t("noPreviousReports"),
        target: "previous",
      });
      return;
    }
    if (nextPage > totalPages) {
      setPaginationNotice({
        message: t("noMoreReports"),
        target: "next",
      });
      return;
    }

    setPaginationNotice(null);
    setListQuery((currentQuery) => ({
      ...currentQuery,
      page: nextPage,
    }));
  }

  async function handleDownloadExport(artifact: ReportArtifactContract, file: ReportExportFileContract) {
    // AI 编辑注释：Reports 列表中的导出文件与详情页共用正式 export_files 记录；
    // 这里仅编排“点击下载”的 UI 状态，文件读取仍交给 reports-api 统一加网关和 session header。
    setDownloadingExportId(file.export_id);
    setError(null);

    try {
      const downloadableFile = await ensureDownloadableReportExport(artifact.id, file);
      const blob = await downloadReportExportFile(downloadableFile);
      downloadBlobAsFile({
        blob,
        fileName: downloadableFile.file_name,
      });
      await refreshReports();
    } catch (downloadError) {
      setError(getErrorMessage(downloadError, t("downloadFailed")));
    } finally {
      setDownloadingExportId(null);
    }
  }

  async function handleArchiveReport() {
    if (!pendingArchiveArtifact) {
      return;
    }

    const artifactId = pendingArchiveArtifact.id;
    setPendingArchiveArtifact(null);
    // AI 编辑注释：删除操作是报表版本归档，不在浏览器本地假删列表项。
    // 成功后重新读取后端列表，确保页面只展示后端仍判定为 active 的 artifact。
    setDeletingArtifactId(artifactId);
    setError(null);

    try {
      await archiveReportArtifact(artifactId);
      await refreshReports();
    } catch (archiveError) {
      setError(getErrorMessage(archiveError, t("deleteFailed")));
    } finally {
      setDeletingArtifactId(null);
    }
  }

  return (
    <div className="space-y-4">
      <ArtifactCatalogHeader
        filters={REPORT_CATALOG_FILTERS.map((filter) => {
          const isActive = listQuery.catalogFilter === filter;
          return (
            <Button
              className="px-4"
              key={filter}
              onClick={() => handleCatalogFilterChange(filter)}
              size="sm"
              type="button"
              variant={isActive ? "toolbarActive" : "toolbar"}
            >
              {readReportFilterLabel(filter, t)}
            </Button>
          );
        })}
        title={t("pageEyebrow")}
      />

      {error ? (
        <section className="rounded-[8px] border border-rose-200 bg-rose-50/90 p-4 shadow-[0_10px_22px_rgba(165,51,51,0.06)]">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <p className="text-sm font-bold text-rose-700">{error}</p>
            <Button
              onClick={() => {
                void refreshReports();
              }}
              size="sm"
              type="button"
              variant="outline"
            >
              {t("refreshList")}
            </Button>
          </div>
        </section>
      ) : null}

      <section className="overflow-hidden rounded-[8px] border border-white/90 bg-white/[0.94] shadow-[var(--shadow-card)]">
        {isLoading ? renderReportsListSkeleton(t) : null}
        {!isLoading && visibleItems.length ? (
          <>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[1180px] text-left text-sm">
                <thead className="border-b border-[color:var(--line)] text-xs font-extrabold text-[color:var(--muted)]">
                  <tr>
                    <th className="px-5 py-4">{t("tableReport")}</th>
                    <th className="px-5 py-4">{t("tableStatus")}</th>
                    <th className="px-5 py-4">{t("tablePeriod")}</th>
                    <th className="px-5 py-4">{t("tableMetrics")}</th>
                    <th className="px-5 py-4">{t("tableGenerated")}</th>
                    <th className="px-5 py-4">{t("tableAction")}</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[color:var(--line)]">
                  {visibleItems.map((item) => (
                    <ReportsListRow
                      deleteLabel={t("deleteReport")}
                      deletingArtifactId={deletingArtifactId}
                      downloadingExportId={downloadingExportId}
                      excelLabel={t("excel")}
                      generatedLabel={t("generated")}
                      item={item}
                      key={item.artifact.id}
                      locale={locale}
                      metricLabels={metricLabels}
                      onArchiveReport={setPendingArchiveArtifact}
                      onDownloadExport={handleDownloadExport}
                      pdfLabel={t("pdf")}
                      pendingReviewLabel={t("pendingReview")}
                      previewLabel={t("preview")}
                      reviewedByFinanceLabel={t("reviewedByFinance")}
                      statusDraftLabel={t("statusDraft")}
                      statusReviewedLabel={t("statusReviewed")}
                      statusSharedLabel={t("statusShared")}
                      versionLabel={t("version")}
                    />
                  ))}
                </tbody>
              </table>
            </div>
            <div className="border-t border-[color:var(--line)] bg-white/[0.96] px-5 py-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="space-y-1">
                  <p className="text-sm font-semibold text-[color:var(--muted)]">
                    {t("pageSummary", { current: listQuery.page, total: totalPages })}
                  </p>
                  <p className="text-xs font-bold text-[color:var(--muted)]">
                    {t("currentPageRows", { count: visibleItems.length })}
                  </p>
                </div>
                <div className="flex gap-2.5">
                  <div className="relative">
                    {paginationNotice?.target === "previous" ? (
                      <p className={PAGINATION_NOTICE_CLASS_NAME} role="status">
                        {paginationNotice.message}
                      </p>
                    ) : null}
                    <Button
                      aria-disabled={listQuery.page <= 1}
                      className={readPaginationButtonClassName(listQuery.page <= 1)}
                      onClick={() => handlePageChange(listQuery.page - 1)}
                      size="sm"
                      type="button"
                      variant="toolbarAction"
                    >
                      {t("previousPage")}
                    </Button>
                  </div>
                  <div className="relative">
                    {paginationNotice?.target === "next" ? (
                      <p className={PAGINATION_NOTICE_CLASS_NAME} role="status">
                        {paginationNotice.message}
                      </p>
                    ) : null}
                    <Button
                      aria-disabled={listQuery.page >= totalPages}
                      className={readPaginationButtonClassName(listQuery.page >= totalPages)}
                      onClick={() => handlePageChange(listQuery.page + 1)}
                      size="sm"
                      type="button"
                      variant="toolbarAction"
                    >
                      {t("nextPage")}
                    </Button>
                  </div>
                </div>
              </div>
            </div>
          </>
        ) : null}
        {!isLoading && !visibleItems.length ? (
          <section className="px-5 py-4">
            <p className="text-base font-semibold text-[color:var(--muted)]">
              {listQuery.catalogFilter === "all" ? t("emptyList") : t("noMatchingReports")}
            </p>
          </section>
        ) : null}
      </section>

      <ConfirmationDialog
        cancelLabel={t("common.cancel")}
        confirmLabel={t("deleteReport")}
        description={t("deleteConfirmDescription")}
        onCancel={() => setPendingArchiveArtifact(null)}
        onConfirm={() => {
          void handleArchiveReport();
        }}
        open={pendingArchiveArtifact !== null}
        title={t("deleteConfirmTitle")}
      />
    </div>
  );
}

function readReportFilterLabel(filter: ReportCatalogFilter, t: ReturnType<typeof useTranslations>) {
  if (filter === "all") {
    return t("allReports");
  }
  if (filter === "pnl") {
    return t("filterPnl");
  }
  if (filter === "bilan") {
    return t("filterBilan");
  }
  return t("filterCashFlow");
}

function renderReportsListSkeleton(t: ReturnType<typeof useTranslations>) {
  // AI 编辑注释：Reports 列表现在和 Approvals 一样先稳定渲染表头和行骨架。
  // 这能让用户一进入页面就知道下方会出现“报表、状态、期间、指标、动作”这些列。
  return (
    <div aria-busy={true} aria-live="polite" className="overflow-x-auto">
      <table className="w-full min-w-[1180px] text-left text-sm">
        <thead className="border-b border-[color:var(--line)] text-xs font-extrabold text-[color:var(--muted)]">
          <tr>
            <th className="px-5 py-4">{t("tableReport")}</th>
            <th className="px-5 py-4">{t("tableStatus")}</th>
            <th className="px-5 py-4">{t("tablePeriod")}</th>
            <th className="px-5 py-4">{t("tableMetrics")}</th>
            <th className="px-5 py-4">{t("tableGenerated")}</th>
            <th className="px-5 py-4">{t("tableAction")}</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-[color:var(--line)]">
          {Array.from({ length: 4 }, (_, rowIndex) => (
            <tr key={`reports-list-skeleton-${rowIndex}`}>
              <td className="px-5 py-4 align-top">
                <div className="flex gap-3">
                  <div className={`${REPORT_SKELETON_BLOCK_CLASS_NAME} h-10 w-10`} />
                  <div className="space-y-2">
                    <div className={`${REPORT_SKELETON_BLOCK_CLASS_NAME} h-5 w-56`} />
                    <div className={`${REPORT_SKELETON_BLOCK_CLASS_NAME} h-3 w-32`} />
                    <div className={`${REPORT_SKELETON_BLOCK_CLASS_NAME} h-3 w-72`} />
                  </div>
                </div>
              </td>
              <td className="px-5 py-4 align-top">
                <div className={`${REPORT_SKELETON_BLOCK_CLASS_NAME} h-7 w-24 rounded-pill`} />
              </td>
              <td className="px-5 py-4 align-top">
                <div className={`${REPORT_SKELETON_BLOCK_CLASS_NAME} h-5 w-36`} />
                <div className={`${REPORT_SKELETON_BLOCK_CLASS_NAME} mt-2 h-3 w-12`} />
              </td>
              <td className="px-5 py-4 align-top">
                <div className="grid gap-2">
                  <div className={`${REPORT_SKELETON_BLOCK_CLASS_NAME} h-8 w-72`} />
                  <div className={`${REPORT_SKELETON_BLOCK_CLASS_NAME} h-8 w-72`} />
                </div>
              </td>
              <td className="px-5 py-4 align-top">
                <div className={`${REPORT_SKELETON_BLOCK_CLASS_NAME} h-5 w-28`} />
              </td>
              <td className="px-5 py-4 align-top">
                <div className={`${REPORT_SKELETON_BLOCK_CLASS_NAME} h-5 w-48`} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function readPaginationButtonClassName(isUnavailable: boolean) {
  // 原生 disabled 按钮不会触发点击事件；这里用视觉禁用和 aria-disabled 保留可解释反馈。
  return isUnavailable ? "cursor-not-allowed opacity-50 hover:bg-white" : undefined;
}

function getErrorMessage(error: unknown, fallback: string) {
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
}

async function ensureDownloadableReportExport(
  artifactId: string,
  file: ReportExportFileContract,
) {
  if (hasReportExportFileDownloadUrl(file)) {
    return file;
  }

  // AI 编辑注释：列表页可能先拿到 artifact 快照里的旧导出占位数据。
  // 只要 URL 不是实体文件端点，就让后端同步准备正式 export_files 记录，
  // 防止把 metadata JSON 当成 PDF/XLSX 下载到本地。
  const prepared = await prepareReportExportNow(artifactId, file.export_format);
  if (!prepared.export_file?.download_url) {
    throw new Error("report_export_not_ready");
  }
  return prepared.export_file;
}

function downloadBlobAsFile({ blob, fileName }: { blob: Blob; fileName: string }) {
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");

  // AI 编辑注释：列表页下载和详情页一致，只短暂创建本地 blob URL；
  // 浏览器完成下载触发后立即释放，避免把导出文件内容留在 React 状态里。
  anchor.href = objectUrl;
  anchor.download = fileName;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 0);
}
