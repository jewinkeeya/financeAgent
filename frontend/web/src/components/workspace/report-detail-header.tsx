import { Link } from "react-router-dom";
import { Badge, Button } from "@keeya/ui";
import type { ReportArtifactContract, ReportExportFileContract } from "@keeya/contracts";

import { formatReportLabel, getReportVerificationTone } from "@/lib/reports-display";

type ReportDetailHeaderProps = {
  artifact: ReportArtifactContract;
  backToReportsLabel: string;
  cashBasisLabel: string;
  comparePreviousLabel: string;
  downloadingExportId: string | null;
  excelLabel: string;
  exceptionTabLabel: string;
  exports: ReportExportFileContract[];
  financeTabLabel: string;
  operatingTabLabel: string;
  reportDetailEyebrow: string;
  traceTabLabel: string;
  versionLabel: string;
  warningLabel: string;
  onDownloadExport: (file: ReportExportFileContract) => void;
  pdfLabel: string;
};

export function ReportDetailHeader({
  artifact,
  backToReportsLabel,
  cashBasisLabel,
  comparePreviousLabel,
  downloadingExportId,
  excelLabel,
  exceptionTabLabel,
  exports,
  financeTabLabel,
  operatingTabLabel,
  reportDetailEyebrow,
  traceTabLabel,
  versionLabel,
  warningLabel,
  onDownloadExport,
  pdfLabel,
}: ReportDetailHeaderProps) {
  const pdfExport = exports.find((file) => file.export_format.toLowerCase() === "pdf");
  const xlsxExport = exports.find((file) => file.export_format.toLowerCase() === "xlsx");
  const warningCount = artifact.warnings.length + artifact.errors.length;

  return (
    <section className="rounded-[8px] border border-white/90 bg-white/[0.95] shadow-[0_22px_54px_rgba(35,57,104,0.12)]">
      <div className="grid gap-4 px-5 py-5 lg:grid-cols-[minmax(0,1fr)_auto]">
        <div className="min-w-0">
          <p className="text-xs font-black uppercase tracking-[0.18em] text-[color:var(--muted)]">
            {reportDetailEyebrow}
          </p>
          <h1 className="mt-2 break-words text-[32px] font-black leading-tight tracking-[-0.04em] text-[color:var(--ink)]">
            {formatReportLabel(artifact.report_type)} · {artifact.period_key}
          </h1>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <Badge variant={getReportVerificationTone(artifact.verification_status)}>
              {artifact.verification_status}{warningCount ? ` · ${warningCount} ${warningLabel}` : ""}
            </Badge>
            <span className="rounded-full border border-[color:var(--line)] bg-[color:var(--surface)] px-3 py-2 text-xs font-black text-[color:var(--ink)]">
              {versionLabel}: v{artifact.version_no} · {artifact.id}
            </span>
            <span className="rounded-full border border-[color:var(--line)] bg-[color:var(--surface)] px-3 py-2 text-xs font-black text-[color:var(--ink)]">
              {cashBasisLabel}
            </span>
          </div>
        </div>

        <div className="flex flex-wrap items-start justify-start gap-2 lg:justify-end">
          <Button disabled size="sm" type="button" variant="outline">
            {comparePreviousLabel}
          </Button>
          {pdfExport ? (
            <DownloadActionButton
              file={pdfExport}
              isDownloading={downloadingExportId === pdfExport.export_id}
              label={pdfLabel}
              onDownload={onDownloadExport}
            />
          ) : null}
          {xlsxExport ? (
            <DownloadActionButton
              file={xlsxExport}
              isDownloading={downloadingExportId === xlsxExport.export_id}
              label={excelLabel}
              onDownload={onDownloadExport}
              variant="primary"
            />
          ) : null}
          <Button asChild size="sm" variant="outline">
            <Link to="/app/artifacts/reports">{backToReportsLabel}</Link>
          </Button>
        </div>
      </div>

      <div className="border-t border-[color:var(--line)] px-5 py-4">
        <div className="flex flex-wrap gap-2">
          <TabPill active label={operatingTabLabel} />
          <TabPill label={financeTabLabel} />
          <TabPill label={exceptionTabLabel} />
          <TabPill label={traceTabLabel} />
        </div>
      </div>
    </section>
  );
}

function DownloadActionButton({
  file,
  isDownloading,
  label,
  onDownload,
  variant = "outline",
}: {
  file: ReportExportFileContract;
  isDownloading: boolean;
  label: string;
  onDownload: (file: ReportExportFileContract) => void;
  variant?: "outline" | "primary";
}) {
  return (
    <Button
      disabled={isDownloading}
      onClick={() => {
        onDownload(file);
      }}
      size="sm"
      type="button"
      variant={variant === "primary" ? "toolbarAction" : "outline"}
    >
      {/* AI 编辑注释：正式导出文件需要鉴权请求头，不能直接渲染 a[href]。
          如果 file 暂无 download_url，详情页会先调用 prepare-now 产出实体文件，再触发浏览器下载。 */}
      {label}
    </Button>
  );
}

function TabPill({ active = false, label }: { active?: boolean; label: string }) {
  return (
    <span
      className={active
        ? "rounded-full bg-[color:var(--ink)] px-4 py-2 text-xs font-black text-white"
        : "rounded-full border border-[color:var(--line)] bg-[color:var(--surface)] px-4 py-2 text-xs font-black text-[color:var(--ink)]"}
    >
      {label}
    </span>
  );
}
