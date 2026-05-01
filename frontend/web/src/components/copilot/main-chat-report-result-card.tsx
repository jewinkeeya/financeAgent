import { useState } from "react";
import { Icon } from "@iconify/react/dist/offline";
import alertTriangle from "@iconify-icons/lucide/alert-triangle";
import fileBarChart2 from "@iconify-icons/lucide/file-bar-chart-2";
import { Link } from "react-router-dom";

import type {
  MainChatReportMetric,
  MainChatReportResultEntry,
  MainChatReportResultItem,
} from "@/lib/main-chat-report-result-card";
import {
  formatMainChatReportDictionaryValue,
  formatMainChatReportStatusValue,
  getMainChatReportCardCopy,
  type MainChatReportCardCopy,
  type MainChatReportCardLanguage,
} from "@/lib/main-chat-report-result-card-copy";
import {
  downloadReportExportFile,
  prepareReportExportNow,
} from "@/lib/reports-api";

type MainChatReportResultCardProps = {
  entry: MainChatReportResultEntry;
};

export function MainChatReportResultCard({ entry }: MainChatReportResultCardProps) {
  const primaryReport = entry.reports[0];
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [downloadingExportKey, setDownloadingExportKey] = useState<string | null>(null);
  if (!primaryReport) {
    return null;
  }

  // AI 编辑注释：Main Chat 报表卡片只读取 adapter 白名单里的结构化 preview。
  // 金额、状态、artifact id 和详情路由都来自后端确定性报表链路；这里的语言和布局
  // 只影响可读性，不重新汇总金额，也不把 assistant 文本当业务真相源。非内置语言的
  // copy 也必须先经过 adapter 白名单合并，不能在组件里直接消费模型原始 JSON。
  const copy = getMainChatReportCardCopy(entry.displayLanguage, entry.customCopy);
  const reportTypeKey = readReportTypeKey(primaryReport);
  const issueCount = entry.warnings.length + entry.errors.length;
  const verificationStatus = entry.verificationStatus ?? primaryReport.verificationStatus ?? entry.status;
  const isMultiReport = entry.reports.length > 1;
  const secondaryReports = entry.reports.slice(1);
  const headerReportTypeLabel = isMultiReport
    ? copy.combinedReportTitleLabel
    : copy.reportTypeLabels[reportTypeKey] ?? primaryReport.label;
  const headerTitleReportTypeLabel = isMultiReport
    ? copy.combinedReportTitleLabel
    : copy.reportTypeTitleLabels[reportTypeKey] ?? primaryReport.label;

  async function handleExportReport(
    report: MainChatReportResultItem,
    exportFormat: "pdf" | "xlsx",
  ) {
    const downloadKey = buildDownloadKey(report.artifactId, exportFormat);
    setDownloadError(null);
    setDownloadingExportKey(downloadKey);

    try {
      const prepared = await prepareReportExportNow(report.artifactId, exportFormat);
      if (!prepared.export_file) {
        throw new Error("report_export_not_ready");
      }
      const blob = await downloadReportExportFile(prepared.export_file);
      downloadBlobAsFile({
        blob,
        fileName: prepared.export_file.file_name,
      });
    } catch {
      setDownloadError(copy.exportFailedLabel);
    } finally {
      setDownloadingExportKey(null);
    }
  }

  return (
    <section
      className="mt-3 overflow-hidden rounded-[8px] border border-[#cbd8ee] bg-white shadow-[0_18px_44px_rgba(32,48,84,0.12)]"
      data-testid="main-chat-report-result-card"
    >
      <div className="bg-[linear-gradient(135deg,#fff7e8_0%,#f8fbff_34%,#eef5ff_100%)] px-4 py-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="flex items-center gap-2 text-[12px] font-black uppercase tracking-[0.18em] text-[#66799f]">
              <Icon className="h-4 w-4" icon={fileBarChart2} />
              {copy.generatedArtifactLabel}
            </p>
            <h3 className="mt-2 text-xl font-black leading-snug text-[#15235a]">
              {buildGeneratedTitle(entry, primaryReport, headerTitleReportTypeLabel)}
            </h3>
            <div className="mt-2 flex flex-wrap gap-2">
              {verificationStatus ? (
                <span className={`inline-flex min-h-8 items-center rounded-full border px-3 text-sm font-black ${readVerificationClassName(verificationStatus)}`}>
                  {copy.verificationLabel} · {formatMainChatReportStatusValue(verificationStatus, copy.verificationStatusValues)}
                </span>
              ) : null}
              <span className="inline-flex min-h-8 items-center rounded-full border border-[#d5e0f2] bg-[#edf4ff] px-3 text-sm font-black text-[#182866]">
                {headerReportTypeLabel}
              </span>
              <span className="inline-flex min-h-8 items-center rounded-full border border-[#d5e0f2] bg-[#f7fbff] px-3 text-sm font-black text-[#182866]">
                {formatPeriodLabel(entry)}
              </span>
            </div>
          </div>

          <div className="min-w-[220px] text-left sm:text-right">
            {primaryReport.versionNo ? (
              <span className="inline-flex min-h-8 items-center rounded-full bg-[#17235f] px-3 text-sm font-black text-white shadow-[0_8px_18px_rgba(23,35,95,0.18)]">
                {copy.versionLabel} v{primaryReport.versionNo}
              </span>
            ) : null}
            <p className="mt-2 break-all font-mono text-sm font-bold leading-5 text-[#65769a]">
              {primaryReport.artifactId}
            </p>
          </div>
        </div>
      </div>

      <div className="border-t border-[#d8e3f3] px-4 py-4">
        {isMultiReport ? (
          <div className="grid gap-2">
            {entry.reports.map((report) => (
              <ReportSummaryRow
                downloadError={downloadError}
                downloadingExportKey={downloadingExportKey}
                key={report.artifactId}
                copy={copy}
                formatLocale={entry.formatLocale}
                language={entry.displayLanguage}
                onExportReport={handleExportReport}
                report={report}
              />
            ))}
          </div>
        ) : primaryReport.metrics.length ? (
          <div className="grid gap-2 lg:grid-cols-3">
            {primaryReport.metrics.map((metric) => (
              <MetricTile
                key={`${primaryReport.artifactId}-${metric.key}`}
                copy={copy}
                formatLocale={entry.formatLocale}
                language={entry.displayLanguage}
                metric={metric}
              />
            ))}
          </div>
        ) : null}

        {issueCount ? (
          <section className={`mt-3 rounded-[8px] border px-3 py-3 ${entry.errors.length ? "border-red-200 bg-red-50" : "border-amber-200 bg-amber-50"}`}>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex min-w-0 items-start gap-3">
                <span className={`grid h-9 w-9 shrink-0 place-items-center rounded-[8px] ${entry.errors.length ? "bg-red-500" : "bg-amber-400"}`}>
                  <Icon className="h-5 w-5 text-white" icon={alertTriangle} />
                </span>
                <div className="min-w-0">
                  <p className={`text-sm font-black leading-5 ${entry.errors.length ? "text-red-900" : "text-amber-900"}`}>
                    {copy.warningTitle(issueCount)}
                  </p>
                  <p className={`mt-1 text-xs font-bold leading-5 ${entry.errors.length ? "text-red-900" : "text-amber-900"}`}>
                    {copy.warningBody}
                  </p>
                </div>
              </div>
              <span className={`rounded-full bg-white px-3 py-1 text-xs font-black shadow-sm ${entry.errors.length ? "text-red-900" : "text-amber-900"}`}>
                {entry.errors.length ? copy.errorBadgeLabel : copy.warningBadgeLabel} · {issueCount}
              </span>
            </div>
          </section>
        ) : null}

        <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap gap-2">
            <MetaChip
              label={copy.templateUsedLabel}
              value={formatMainChatReportDictionaryValue(
                entry.templateUsed ?? primaryReport.templateUsed,
                copy.templateValues,
              )}
            />
            <MetaChip
              label={copy.sourceModeLabel}
              value={formatMainChatReportDictionaryValue(entry.sourceMode, copy.sourceModeValues)}
            />
            <MetaChip label={copy.strictModeLabel} value={formatBoolean(entry.strictMode, entry.displayLanguage)} />
          </div>

          {!isMultiReport ? (
            <ReportActionGroup
              copy={copy}
              downloadError={downloadError}
              downloadingExportKey={downloadingExportKey}
              language={entry.displayLanguage}
              onExportReport={handleExportReport}
              report={primaryReport}
            />
          ) : null}
        </div>

        {!isMultiReport && secondaryReports.length ? (
          <div className="mt-3 rounded-[8px] border border-dashed border-[#cbd8ee] bg-[#f8fbff] px-3 py-2">
            <p className="text-xs font-black uppercase tracking-[0.14em] text-[#66799f]">
              {copy.additionalReportsLabel}
            </p>
            <div className="mt-2 flex flex-wrap gap-2">
              {secondaryReports.map((report) => {
                const secondaryReportTypeKey = readReportTypeKey(report);
                return (
                  <Link
                    className="inline-flex min-h-9 items-center rounded-full border border-[#d5e0f2] bg-white px-3 text-xs font-black text-[#182866] transition hover:border-[#2f5cf6] hover:text-[#2f5cf6]"
                    key={report.artifactId}
                    to={report.detailUrl}
                  >
                    {copy.reportTypeLabels[secondaryReportTypeKey] ?? report.label}
                  </Link>
                );
              })}
            </div>
          </div>
        ) : null}

        <p className="mt-3 rounded-[8px] border border-dashed border-[#cbd8ee] bg-white px-3 py-2 text-xs font-bold leading-5 text-[#66799f]">
          {copy.cashBasisDisclaimer}
        </p>
      </div>
    </section>
  );
}

function MetricTile({
  copy,
  formatLocale,
  language,
  metric,
}: {
  copy: MainChatReportCardCopy;
  formatLocale: string;
  language: MainChatReportCardLanguage;
  metric: MainChatReportMetric;
}) {
  const metricCopy = copy.metricLabels[metric.key] ?? {
    helper: "",
    label: metric.key.replaceAll("_", " "),
  };

  return (
    <div className="min-h-[116px] rounded-[8px] border border-[#dbe4ef] bg-[#f7fbff] px-4 py-3 shadow-[0_8px_18px_rgba(45,65,104,0.07)]">
      <p className="text-sm font-black uppercase tracking-[0.04em] text-[#6f80a6]">
        {metricCopy.label}
      </p>
      <p className={`mt-2 text-[22px] font-black leading-tight tabular-nums ${readMetricValueClassName(metric)}`}>
        {formatCardCurrency(metric.valueMinor, formatLocale)}
      </p>
      {metricCopy.helper ? (
        <p className="mt-2 text-xs font-black leading-5 text-[#6f80a6]">
          {metricCopy.helper}
        </p>
      ) : null}
    </div>
  );
}

function ReportSummaryRow({
  copy,
  downloadError,
  downloadingExportKey,
  formatLocale,
  language,
  onExportReport,
  report,
}: {
  copy: MainChatReportCardCopy;
  downloadError: string | null;
  downloadingExportKey: string | null;
  formatLocale: string;
  language: MainChatReportCardLanguage;
  onExportReport: (report: MainChatReportResultItem, exportFormat: "pdf" | "xlsx") => void;
  report: MainChatReportResultItem;
}) {
  const reportTypeKey = readReportTypeKey(report);

  return (
    <article className="grid gap-3 rounded-[8px] border border-[#dbe4ef] bg-[#f7fbff] px-4 py-3 shadow-[0_8px_18px_rgba(45,65,104,0.07)] lg:grid-cols-[minmax(200px,0.8fr)_minmax(0,2fr)_auto] lg:items-start">
      <div className="min-w-0">
        <p className="text-sm font-black leading-5 text-[#15235a]">
          {copy.reportTypeLabels[reportTypeKey] ?? report.label}
        </p>
        <p className="mt-1 flex min-h-8 items-center break-all font-mono text-xs font-bold text-[#65769a]">
          {report.artifactId}
        </p>
      </div>
      {report.metrics.length ? (
        <div className="grid gap-2 sm:grid-cols-3">
          {report.metrics.map((metric) => (
            <MetricInlineRow
              key={`${report.artifactId}-${metric.key}`}
              copy={copy}
              formatLocale={formatLocale}
              language={language}
              metric={metric}
            />
          ))}
        </div>
      ) : null}
      <ReportActionGroup
        alignWithSummaryValues
        copy={copy}
        downloadError={downloadError}
        downloadingExportKey={downloadingExportKey}
        language={language}
        onExportReport={onExportReport}
        report={report}
      />
    </article>
  );
}

function ReportActionGroup({
  alignWithSummaryValues = false,
  copy,
  downloadError,
  downloadingExportKey,
  language,
  onExportReport,
  report,
}: {
  alignWithSummaryValues?: boolean;
  copy: MainChatReportCardCopy;
  downloadError: string | null;
  downloadingExportKey: string | null;
  language: MainChatReportCardLanguage;
  onExportReport: (report: MainChatReportResultItem, exportFormat: "pdf" | "xlsx") => void;
  report: MainChatReportResultItem;
}) {
  return (
    // 横向摘要行没有按钮标题行，用顶部留白让三个按钮的底边和金额文本框底边对齐。
    <div
      className={`flex flex-col items-start gap-1 lg:items-end ${
        alignWithSummaryValues ? "lg:pt-5" : ""
      }`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <Link
          className="inline-flex min-h-9 items-center rounded-[8px] bg-[#4f8df7] px-3 text-xs font-black text-white shadow-[0_10px_22px_rgba(79,141,247,0.20)] transition hover:-translate-y-0.5 hover:bg-[#3778ef]"
          to={report.detailUrl}
        >
          <span className="text-white">{copy.openDetailLabel}</span>
        </Link>
        <ReportExportButton
          exportFormat="pdf"
          isDownloading={downloadingExportKey === buildDownloadKey(report.artifactId, "pdf")}
          label={copy.exportPdfLabel}
          onExportReport={onExportReport}
          report={report}
        />
        <ReportExportButton
          exportFormat="xlsx"
          isDownloading={downloadingExportKey === buildDownloadKey(report.artifactId, "xlsx")}
          label={copy.exportExcelLabel}
          onExportReport={onExportReport}
          report={report}
        />
      </div>
      {downloadError ? (
        <p className="text-xs font-bold text-red-700">{downloadError}</p>
      ) : null}
    </div>
  );
}

function ReportExportButton({
  exportFormat,
  isDownloading,
  label,
  onExportReport,
  report,
}: {
  exportFormat: "pdf" | "xlsx";
  isDownloading: boolean;
  label: string;
  onExportReport: (report: MainChatReportResultItem, exportFormat: "pdf" | "xlsx") => void;
  report: MainChatReportResultItem;
}) {
  return (
    <button
      className="inline-flex min-h-9 items-center rounded-[8px] border border-[#d5e0f2] bg-white px-3 text-xs font-black text-[#182866] shadow-[0_6px_14px_rgba(45,65,104,0.06)] transition hover:-translate-y-0.5 hover:border-[#4f8df7] hover:text-[#2f5cf6] disabled:pointer-events-none disabled:opacity-55"
      disabled={isDownloading}
      onClick={() => {
        // AI 编辑注释：Main Chat 卡片只有 artifact id，没有 export_files 详情。
        // 点击导出时必须先调用后端 prepare-now 产出正式文件，再复用鉴权下载接口。
        onExportReport(report, exportFormat);
      }}
      type="button"
    >
      {label}
    </button>
  );
}

function MetricInlineRow({
  copy,
  formatLocale,
  language,
  metric,
}: {
  copy: MainChatReportCardCopy;
  formatLocale: string;
  language: MainChatReportCardLanguage;
  metric: MainChatReportMetric;
}) {
  const metricCopy = copy.metricLabels[metric.key] ?? {
    helper: "",
    label: metric.key.replaceAll("_", " "),
  };

  return (
    // 金额项外层只负责列内排版，不绘制背景和边框；金额框用直角并吃满列宽，方便横向扫描。
    <div className="flex flex-col">
      <span className="truncate text-sm font-black leading-5 text-[#15235a]">
        {metricCopy.label}
      </span>
      <span className={`mt-1 flex min-h-8 w-full items-center rounded-none border border-[#e3ebf6] bg-[#fbfdff] px-3 text-sm font-black tabular-nums ${readMetricValueClassName(metric)}`}>
        {formatCardCurrency(metric.valueMinor, formatLocale)}
      </span>
    </div>
  );
}

function MetaChip({ label, value }: { label: string; value: string }) {
  return (
    <span className="inline-flex min-h-8 items-center rounded-full border border-[#d5e0f2] bg-white px-3 text-xs font-black text-[#182866]">
      <span className="mr-2 text-[#6f80a6]">{label}</span>
      {value}
    </span>
  );
}

function buildGeneratedTitle(
  entry: MainChatReportResultEntry,
  report: MainChatReportResultItem,
  reportTypeLabel: string,
) {
  // AI 编辑注释：标题需要同时满足中文/英文自然表达和月度报表快速扫描。
  // 当期间刚好覆盖整月时展示“2026 年 5 月”或“May 2026”，否则回退到精确日期范围。
  // 多报表结果代表“整套财务报表”，不能继续沿用第一张利润表的单报表标题。
  const period = formatPeriodTitle(entry, report.label, entry.reports.length > 1);
  const copy = getMainChatReportCardCopy(entry.displayLanguage, entry.customCopy);
  return copy.generatedTitle(period, reportTypeLabel);
}

function formatPeriodTitle(
  entry: MainChatReportResultEntry,
  fallback: string,
  compactChineseMonth = false,
) {
  const monthParts = readFullMonthParts(entry.periodFrom, entry.periodTo);
  if (monthParts) {
    if (entry.displayLanguage === "zh") {
      return compactChineseMonth
        ? `${monthParts.year}年${monthParts.month}月`
        : `${monthParts.year} 年 ${monthParts.month} 月`;
    }
    return new Intl.DateTimeFormat(entry.formatLocale, {
      month: "long",
      timeZone: "UTC",
      year: "numeric",
    }).format(new Date(Date.UTC(monthParts.year, monthParts.month - 1, 1)));
  }

  if (entry.periodFrom && entry.periodTo) {
    return entry.displayLanguage === "zh"
      ? `${entry.periodFrom} 至 ${entry.periodTo}`
      : `${entry.periodFrom} to ${entry.periodTo}`;
  }

  return entry.displayLanguage === "zh" ? fallback : "Selected period";
}

function formatPeriodLabel(entry: MainChatReportResultEntry) {
  if (!entry.periodFrom || !entry.periodTo) {
    return getMainChatReportCardCopy(entry.displayLanguage, entry.customCopy).periodFallback;
  }
  return entry.displayLanguage === "zh"
    ? `${entry.periodFrom} 至 ${entry.periodTo}`
    : `${entry.periodFrom} to ${entry.periodTo}`;
}

function readFullMonthParts(periodFrom: string | null, periodTo: string | null) {
  const from = parseDateParts(periodFrom);
  const to = parseDateParts(periodTo);
  if (!from || !to || from.year !== to.year || from.month !== to.month || from.day !== 1) {
    return null;
  }

  const lastDay = new Date(Date.UTC(from.year, from.month, 0)).getUTCDate();
  return to.day === lastDay ? { month: from.month, year: from.year } : null;
}

function parseDateParts(value: string | null) {
  const match = value?.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!match) {
    return null;
  }
  return {
    day: Number(match[3]),
    month: Number(match[2]),
    year: Number(match[1]),
  };
}

function readReportTypeKey(report: MainChatReportResultItem) {
  const rawType = report.reportType.trim().toLowerCase();
  if (rawType) {
    return rawType;
  }
  if (report.artifactId.includes("_pnl_")) {
    return "pnl";
  }
  if (report.artifactId.includes("_bilan_")) {
    return "bilan";
  }
  if (report.artifactId.includes("_cash_flow_") || report.artifactId.includes("_cashflow_")) {
    return "cash_flow";
  }
  return "pnl";
}

function formatBoolean(value: boolean | null, language: MainChatReportCardLanguage) {
  if (value === null) {
    return "—";
  }
  if (language === "zh") {
    return value ? "是" : "否";
  }
  return value ? "true" : "false";
}

function formatCardCurrency(
  amountMinor: number | null | undefined,
  formatLocale: string,
) {
  if (amountMinor == null) {
    return "—";
  }

  const amount = amountMinor / 100;
  const formatter = new Intl.NumberFormat(formatLocale, {
    maximumFractionDigits: 2,
    minimumFractionDigits: 2,
  });
  const sign = amount < 0 ? "-" : "";
  return `${sign}${formatter.format(Math.abs(amount))} EUR`;
}

function readVerificationClassName(value: string) {
  if (value === "PASS") {
    return "border-emerald-200 bg-emerald-50 text-emerald-800";
  }
  if (value === "FAIL") {
    return "border-red-200 bg-red-50 text-red-800";
  }
  return "border-amber-200 bg-amber-50 text-amber-800";
}

function readMetricValueClassName(metric: MainChatReportMetric) {
  if (metric.tone === "positive") {
    return "text-[#159447]";
  }
  if (metric.tone === "negative") {
    return "text-[#c82420]";
  }
  if (metric.tone === "warning") {
    return "text-[#9a5b00]";
  }
  return "text-[#182866]";
}

function buildDownloadKey(artifactId: string, exportFormat: "pdf" | "xlsx") {
  return `${artifactId}:${exportFormat}`;
}

function downloadBlobAsFile({ blob, fileName }: { blob: Blob; fileName: string }) {
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");

  // AI 编辑注释：Main Chat 下载按钮复用浏览器原生下载能力。
  // blob URL 只在本次点击内临时存在，触发下载后立即释放，避免把报表文件内容放进 React 状态。
  anchor.href = objectUrl;
  anchor.download = fileName;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 0);
}
