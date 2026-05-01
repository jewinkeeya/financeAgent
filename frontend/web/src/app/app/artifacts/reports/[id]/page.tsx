"use client";

import { useEffect, useMemo, useState } from "react";
import { useParams } from "react-router-dom";
import type { ReportArtifactContract, ReportExportFileContract } from "@keeya/contracts";

import { ReportDetailHeader } from "@/components/workspace/report-detail-header";
import { ReportDetailSidebar } from "@/components/workspace/report-detail-sidebar";
import { ReportSectionTable } from "@/components/workspace/report-section-table";
import { useWorkspaceAssistantArtifactContext } from "@/components/workspace/workspace-assistant-artifact-context";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import { ApiError } from "@/lib/api-client";
import {
  downloadReportExportFile,
  fetchReportDetail,
  fetchReportExportMetadata,
  fetchReportOwnerReviewChecklist,
  hasReportExportFileDownloadUrl,
  prepareReportExportNow,
  type ReportOwnerReviewChecklist,
} from "@/lib/reports-api";
import { buildReportSectionCards } from "@/lib/reports-display";
import { buildReportWorkspaceArtifactContext } from "@/lib/workspace-assistant-context";
import { NotFoundPage } from "@/pages/not-found-page";

export default function ReportDetailPage() {
  const { id } = useParams();
  const locale = useLocale();
  const t = useTranslations("artifacts.reports");

  const [artifact, setArtifact] = useState<ReportArtifactContract | null>(null);
  const [exports, setExports] = useState<ReportExportFileContract[]>([]);
  const [ownerReviewChecklist, setOwnerReviewChecklist] = useState<ReportOwnerReviewChecklist | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [downloadingExportId, setDownloadingExportId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  const assistantArtifactContext = useMemo(
    () =>
      artifact
        ? buildReportWorkspaceArtifactContext({
            artifact: {
              ...artifact,
              exports,
            },
          })
        : null,
    [artifact, exports],
  );

  // AI 编辑注释：报表页右侧助手需要知道当前 artifact 的期间、版本、校验状态和 trace 引用。
  // 这里只发布 sanitized 摘要；导出文件下载地址仍留在页面按钮和鉴权下载流程里。
  useWorkspaceAssistantArtifactContext(assistantArtifactContext);

  useEffect(() => {
    if (!id) {
      setNotFound(true);
      return;
    }

    const artifactId = id;
    let active = true;

    async function loadArtifact() {
      // AI 编辑注释：首屏只等待 artifact 快照。export metadata 和 owner review checklist
      // 属于右侧增强信息，必须后台补齐，避免一个慢接口把整张报表卡在 Loading。
      setIsLoading(true);
      setOwnerReviewChecklist(null);

      try {
        const supplementalDetailPromise = Promise.allSettled([
          fetchReportExportMetadata(artifactId),
          fetchReportOwnerReviewChecklist(artifactId),
        ]);
        const detailResponse = await fetchReportDetail(artifactId);
        if (!active) {
          return;
        }

        setArtifact(detailResponse.artifact);
        setExports(detailResponse.artifact.exports);
        setError(null);
        setNotFound(false);
        setIsLoading(false);
        void supplementalDetailPromise.then(([exportResult, ownerReviewResult]) => {
          if (!active) {
            return;
          }

          // AI 编辑注释：补充接口失败不再覆盖主报表详情。
          // 用户先看到正式 artifact 快照，导出元数据或 owner checklist 稍后成功时再增量刷新侧栏。
          if (exportResult.status === "fulfilled") {
            setExports(exportResult.value.exports);
          }
          if (ownerReviewResult.status === "fulfilled") {
            setOwnerReviewChecklist(ownerReviewResult.value);
          }
        });
      } catch (loadError) {
        if (!active) {
          return;
        }

        if (loadError instanceof ApiError && loadError.status === 404) {
          setNotFound(true);
        } else {
          setError(getErrorMessage(loadError, t("emptyList")));
        }
        setArtifact(null);
        setExports([]);
        setOwnerReviewChecklist(null);
      } finally {
        if (active) {
          setIsLoading(false);
        }
      }
    }

    void loadArtifact();

    return () => {
      active = false;
    };
  }, [id, t]);

  if (notFound) {
    return <NotFoundPage />;
  }

  if (isLoading && !artifact) {
    return (
      <div className="space-y-4">
        <section className="rounded-[8px] border border-white/90 bg-white/[0.92] p-5 shadow-[var(--shadow-card)]">
          <p className="text-sm font-bold text-[color:var(--muted)]">{t("common.loading")}</p>
        </section>
      </div>
    );
  }

  if (!artifact) {
    return (
      <div className="space-y-4">
        <section className="rounded-[8px] border border-rose-200 bg-rose-50/70 p-4 shadow-[var(--shadow-card)]">
          <p className="text-sm font-bold text-rose-700">{error ?? t("emptyList")}</p>
        </section>
      </div>
    );
  }

  const artifactId = artifact.id;
  const sectionCards = buildReportSectionCards(artifact);

  async function handleDownloadExport(file: ReportExportFileContract) {
    setDownloadingExportId(file.export_id);
    setError(null);

    try {
      const downloadableFile = await ensureDownloadableReportExport(artifactId, file);
      setExports((currentExports) => replacePreparedExport(currentExports, downloadableFile));
      const blob = await downloadReportExportFile(downloadableFile);
      downloadBlobAsFile({
        blob,
        fileName: downloadableFile.file_name,
      });
    } catch (downloadError) {
      setError(getErrorMessage(downloadError, t("downloadFailed")));
    } finally {
      setDownloadingExportId(null);
    }
  }

  return (
    <div className="space-y-4">
      <ReportDetailHeader
        artifact={artifact}
        backToReportsLabel={t("backToReports")}
        cashBasisLabel={t("cashBasisReport")}
        comparePreviousLabel={t("comparePrevious")}
        downloadingExportId={downloadingExportId}
        excelLabel={t("excel")}
        exceptionTabLabel={t("exceptionTab")}
        exports={exports}
        financeTabLabel={t("financeTab")}
        onDownloadExport={handleDownloadExport}
        operatingTabLabel={t("operatingResult")}
        pdfLabel={t("pdf")}
        reportDetailEyebrow={t("reportDetailEyebrow")}
        traceTabLabel={t("traceTab")}
        versionLabel={t("version")}
        warningLabel={t("warnings")}
      />

      {error ? (
        <section className="rounded-[8px] border border-rose-200 bg-rose-50/70 p-4 shadow-[var(--shadow-card)]">
          <p className="text-sm font-bold text-rose-700">{error}</p>
        </section>
      ) : null}

      {/* AI 编辑注释：右侧告警和追溯侧栏可能远高于左侧报表表格。
          外层网格必须从顶部对齐，左侧表格列也必须按内容起始排列，避免 CSS Grid（Cascading Style Sheets Grid Layout，层叠样式表网格布局）默认 stretch
          把每张报表 section 平均撑高，形成用户看到的大块空白。 */}
      <section className="grid items-start gap-4 rounded-[8px] border border-white/90 bg-white/[0.74] p-3 shadow-[var(--shadow-card)] xl:grid-cols-[1.1fr_0.62fr]">
        <div className="grid content-start gap-4">
          {sectionCards.length ? sectionCards.map((card) => (
            <ReportSectionTable
              card={card}
              key={card.id}
              locale={locale}
              rowLabel={t("row")}
              rowSnapshotLabel={t("rowLevelSnapshot")}
            />
          )) : (
            <section className="rounded-[8px] border border-white/90 bg-white/[0.92] p-4 shadow-[var(--shadow-card)]">
              <p className="text-sm font-bold text-[color:var(--muted)]">{t("noSections")}</p>
            </section>
          )}
        </div>

        <ReportDetailSidebar
          artifact={artifact}
          exportFilesLabel={t("exportFiles")}
          exports={exports}
          generatedLabel={t("generated")}
          locale={locale}
          noExportsLabel={t("noExports")}
          ownerReviewChecklist={ownerReviewChecklist}
          ownerReviewLabels={{
            markedUndeliverable: t("ownerReview.markedUndeliverable"),
            pendingReview: t("ownerReview.pendingReview"),
            reviewPassed: t("ownerReview.reviewPassed"),
            title: t("ownerReview.title"),
          }}
          reviewSidebarTitle={t("reviewSidebarTitle")}
          sourceModeLabel={t("sourceMode")}
          strictModeLabel={t("strictMode")}
          templateUsedLabel={t("templateUsed")}
          traceReferencesLabel={t("traceReferences")}
          warningLabel={t("warnings")}
        />
      </section>
    </div>
  );
}

function downloadBlobAsFile({ blob, fileName }: { blob: Blob; fileName: string }) {
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");

  // AI 编辑注释：下载动作仍由浏览器原生能力完成，但文件内容已经由
  // requestBlob 带鉴权头取回；这样既保留“用户点击后下载”的交互，也避免
  // 把受保护的 report export URL 交给无法携带 session header 的裸链接。
  anchor.href = objectUrl;
  anchor.download = fileName;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 0);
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

  // AI 编辑注释：旧 artifact 可能把导出元数据接口误写进 download_url。
  // 这里统一按“没有实体文件 URL”处理，先请求 prepare-now 走正式 worker/checker 链路，
  // 再拿 export_files 的 `/export/files/{export_id}` 地址下载真实 PDF/XLSX。
  const prepared = await prepareReportExportNow(artifactId, file.export_format);
  if (!prepared.export_file?.download_url) {
    throw new Error("report_export_not_ready");
  }
  return prepared.export_file;
}

function replacePreparedExport(
  currentExports: ReportExportFileContract[],
  preparedFile: ReportExportFileContract,
) {
  const nextExports = currentExports.map((file) => (
    file.export_format === preparedFile.export_format ? preparedFile : file
  ));
  if (nextExports.some((file) => file.export_id === preparedFile.export_id)) {
    return nextExports;
  }
  return [preparedFile, ...nextExports];
}
