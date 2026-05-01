import { Link } from "react-router-dom";
import { Badge } from "@keeya/ui";
import type { ReportArtifactContract, ReportArtifactListItemContract, ReportExportFileContract } from "@keeya/contracts";

import {
  buildReportCatalogMetrics,
  formatMinorCurrency,
  getReportVerificationTone,
  type ReportCatalogMetric,
  type ReportCatalogMetricKey,
} from "@/lib/reports-display";

type ReportsListRowProps = {
  deleteLabel: string;
  deletingArtifactId: string | null;
  downloadingExportId: string | null;
  excelLabel: string;
  generatedLabel: string;
  item: ReportArtifactListItemContract;
  locale: string;
  metricLabels: Record<ReportCatalogMetricKey, string>;
  onArchiveReport: (artifact: ReportArtifactContract) => void;
  onDownloadExport: (artifact: ReportArtifactContract, file: ReportExportFileContract) => void;
  pendingReviewLabel: string;
  pdfLabel: string;
  previewLabel: string;
  reviewedByFinanceLabel: string;
  statusDraftLabel: string;
  statusReviewedLabel: string;
  statusSharedLabel: string;
  versionLabel: string;
};

export function ReportsListRow({
  deleteLabel,
  deletingArtifactId,
  downloadingExportId,
  excelLabel,
  generatedLabel,
  item,
  locale,
  metricLabels,
  onArchiveReport,
  onDownloadExport,
  pendingReviewLabel,
  pdfLabel,
  previewLabel,
  reviewedByFinanceLabel,
  statusDraftLabel,
  statusReviewedLabel,
  statusSharedLabel,
  versionLabel,
}: ReportsListRowProps) {
  const artifact = item.artifact;
  const metrics = buildReportCatalogMetrics(artifact);
  const pdfExport = readExportFile(artifact.exports, "pdf");
  const excelExport = readExportFile(artifact.exports, "xlsx");
  const title = item.title?.trim() || buildFallbackTitle(artifact.report_type, artifact.period_key, locale);
  const subtitle = item.subtitle?.trim() || buildFallbackSubtitle(artifact.report_type, artifact.template_used);
  const statusMeta = readStatusMeta({
    pendingReviewLabel,
    reviewedByFinanceLabel,
    statusDraftLabel,
    statusReviewedLabel,
    statusSharedLabel,
    verificationStatus: artifact.verification_status,
  });
  const deleting = deletingArtifactId === artifact.id;

  return (
    <tr>
      <td className="px-5 py-4 align-top">
        <div className="flex min-w-[260px] gap-3">
          <ReportBarIcon />
          <div className="min-w-0">
            <p className="max-w-[360px] truncate font-extrabold text-[color:var(--ink)]">{title}</p>
            <p className="mt-1 text-xs font-bold text-[color:var(--muted)]">{subtitle}</p>
            <p className="mt-1 break-all text-xs font-semibold text-[color:var(--muted)]">{artifact.id}</p>
          </div>
        </div>
      </td>
      <td className="px-5 py-4 align-top">
        <Badge className="whitespace-nowrap" variant={getReportVerificationTone(artifact.verification_status)}>
          {statusMeta.label}
        </Badge>
        {statusMeta.detail ? (
          <p className="mt-2 text-xs font-bold text-[color:var(--muted)]">{statusMeta.detail}</p>
        ) : null}
      </td>
      <td className="px-5 py-4 align-top">
        <p className="whitespace-nowrap font-semibold text-[color:var(--ink)]">
          {formatPeriodRange(artifact.period_from, artifact.period_to, locale)}
        </p>
        <p className="mt-1 text-xs font-bold text-[color:var(--muted)]">
          {versionLabel} {artifact.version_no}
        </p>
      </td>
      <td className="px-5 py-4 align-top">
        <div className="grid min-w-[280px] gap-2">
          {metrics.length ? metrics.map((metric) => (
            <div
              className="grid grid-cols-[minmax(0,1fr)_auto] gap-3 rounded-[8px] bg-[color:var(--surface)] px-3 py-2"
              key={metric.key}
            >
              <span className="truncate text-xs font-bold text-[color:var(--muted)]">
                {metricLabels[metric.key]}
              </span>
              <span className={`text-xs font-extrabold tabular-nums ${readMetricValueClassName(metric)}`}>
                {formatMinorCurrency(metric.valueMinor, "EUR", locale)}
              </span>
            </div>
          )) : (
            <span className="text-sm font-semibold text-[color:var(--muted)]">—</span>
          )}
        </div>
      </td>
      <td className="px-5 py-4 align-top">
        <p className="whitespace-nowrap font-semibold text-[color:var(--ink)]">
          {buildGeneratedMeta(generatedLabel, artifact.generated_at, locale)}
        </p>
        <p className="mt-1 text-xs font-bold uppercase text-[color:var(--muted)]">{artifact.report_type}</p>
      </td>
      <td className="px-5 py-4 align-top">
        <div className="flex min-w-[280px] flex-wrap items-center gap-x-4 gap-y-2">
          <Link
            className="font-extrabold text-[color:var(--brand-end)] underline-offset-4 hover:underline"
            to={`/app/artifacts/reports/${artifact.id}`}
          >
            {previewLabel}
          </Link>
          <ExportActionButton
            artifact={artifact}
            file={pdfExport}
            isDownloading={downloadingExportId === pdfExport?.export_id}
            label={pdfLabel}
            onDownload={onDownloadExport}
          />
          <ExportActionButton
            artifact={artifact}
            file={excelExport}
            isDownloading={downloadingExportId === excelExport?.export_id}
            label={excelLabel}
            onDownload={onDownloadExport}
          />
          <button
            className="font-extrabold text-rose-600 underline-offset-4 hover:underline disabled:pointer-events-none disabled:opacity-50"
            disabled={deleting}
            onClick={() => {
              // AI 编辑注释：列表行只发起“请求确认删除”的意图。
              // 真正归档动作必须在页面层弹出确认框后再调用后端，避免误点直接改变列表状态。
              onArchiveReport(artifact);
            }}
            type="button"
          >
            {deleteLabel}
          </button>
        </div>
      </td>
    </tr>
  );
}

function ReportBarIcon() {
  return (
    <div className="grid h-10 w-10 shrink-0 place-items-center rounded-[8px] border border-[#ebe4d7] bg-[#faf8f3]">
      <div className="flex items-end gap-[2px]">
        <span className="h-6 w-[4px] rounded-full bg-[#66b23d]" />
        <span className="h-8 w-[4px] rounded-full bg-[#2f7cf6]" />
        <span className="h-4 w-[4px] rounded-full bg-[#ef6d4b]" />
      </div>
    </div>
  );
}

function ExportActionButton({
  artifact,
  file,
  isDownloading,
  label,
  onDownload,
}: {
  artifact: ReportArtifactContract;
  file: ReportExportFileContract | undefined;
  isDownloading: boolean;
  label: string;
  onDownload: (artifact: ReportArtifactContract, file: ReportExportFileContract) => void;
}) {
  if (!file) {
    return <span className="font-extrabold text-[color:var(--muted)] opacity-55">{label}</span>;
  }

  return (
    <button
      className="font-extrabold text-[color:var(--brand-end)] underline-offset-4 hover:underline disabled:pointer-events-none disabled:opacity-50"
      disabled={isDownloading}
      onClick={() => {
        // AI 编辑注释：列表行只传递 artifact 和 export 元数据给页面层。
        // 如果当前 export 还没有 download_url，页面层会先走 prepare-now 补齐实体文件，
        // 再复用鉴权 blob 下载，避免表格行自己拼接或生成 API URL。
        onDownload(artifact, file);
      }}
      type="button"
    >
      {label}
    </button>
  );
}

function buildGeneratedMeta(generatedLabel: string, generatedAt: string | null | undefined, locale: string) {
  if (!generatedAt) {
    return generatedLabel;
  }
  return `${generatedLabel} ${formatArtifactDate(generatedAt, locale)}`;
}

function buildFallbackTitle(reportType: string, periodKey: string, locale: string) {
  return `${readCatalogReportTitle(reportType)} ${formatPeriodKeyLabel(periodKey, locale)}`;
}

function buildFallbackSubtitle(reportType: string, templateUsed: string) {
  return `${readCatalogReportSubtitle(reportType)} · ${formatTemplateLabel(templateUsed)}`;
}

function formatArtifactDate(value: string, locale: string) {
  return new Intl.DateTimeFormat(locale, {
    day: "2-digit",
    month: "short",
  }).format(new Date(value));
}

function formatPeriodRange(periodFrom: string, periodTo: string, locale: string) {
  return `${formatArtifactDate(periodFrom, locale)} - ${formatArtifactDate(periodTo, locale)}`;
}

function formatPeriodKeyLabel(periodKey: string, locale: string) {
  const [year, month] = periodKey.split("-");
  if (!year || !month) {
    return periodKey;
  }

  const normalizedDate = new Date(Number(year), Number(month) - 1, 1);
  const formattedDate = new Intl.DateTimeFormat(locale, {
    month: "long",
    year: "numeric",
  }).format(normalizedDate);

  return formattedDate.charAt(0).toUpperCase() + formattedDate.slice(1);
}

function formatTemplateLabel(value: string) {
  if (value === "abrege") {
    return "Système abrégé";
  }
  if (value === "base") {
    return "Système de base";
  }
  return value;
}

function readCatalogReportTitle(reportType: string) {
  if (reportType === "pnl") {
    return "Compte de résultat";
  }
  if (reportType === "bilan") {
    return "Bilan";
  }
  return "Cash flow";
}

function readCatalogReportSubtitle(reportType: string) {
  if (reportType === "pnl") {
    return "P&L";
  }
  if (reportType === "bilan") {
    return "Balance sheet";
  }
  return "Cash flow";
}

function readStatusMeta({
  pendingReviewLabel,
  reviewedByFinanceLabel,
  statusDraftLabel,
  statusReviewedLabel,
  statusSharedLabel,
  verificationStatus,
}: {
  pendingReviewLabel: string;
  reviewedByFinanceLabel: string;
  statusDraftLabel: string;
  statusReviewedLabel: string;
  statusSharedLabel: string;
  verificationStatus: string;
}) {
  if (verificationStatus === "PASS") {
    return {
      detail: reviewedByFinanceLabel,
      label: statusReviewedLabel,
    };
  }
  if (verificationStatus === "WARN") {
    return {
      detail: pendingReviewLabel,
      label: statusSharedLabel,
    };
  }
  return {
    detail: "",
    label: statusDraftLabel,
  };
}

function readMetricValueClassName(metric: ReportCatalogMetric) {
  if (metric.tone === "positive") {
    return "text-[#67a73c]";
  }
  if (metric.tone === "negative") {
    return "text-[#e85b52]";
  }
  if (metric.tone === "warning") {
    return "text-[#c98622]";
  }
  return "text-[color:var(--ink)]";
}

function readExportFile(files: ReportExportFileContract[], format: string) {
  return files.find((file) => file.export_format.toLowerCase() === format);
}
