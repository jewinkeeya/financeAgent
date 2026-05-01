import { Link } from "react-router-dom";
import { Button } from "@keeya/ui";
import type { ReportArtifactContract } from "@keeya/contracts";

import { StatusBadge } from "@/components/workspace/status-badge";
import {
  buildReportArtifactSummary,
  formatMinorCurrency,
  formatReportLabel,
  getReportVerificationTone,
  type ReportArtifactSummaryMetricKey,
} from "@/lib/reports-display";

type ReportsDashboardEntryProps = {
  artifact: ReportArtifactContract | null;
  emptyLabel: string;
  errorLabel: string;
  generatedLabel: string;
  isError: boolean;
  isLoading: boolean;
  loadingLabel: string;
  locale: string;
  metricLabels: Record<ReportArtifactSummaryMetricKey, string>;
  openDetailLabel: string;
  openWorkspaceLabel: string;
  templateUsedLabel: string;
  title: string;
  description: string;
  warningCountLabel: string;
};

export function ReportsDashboardEntry({
  artifact,
  description,
  emptyLabel,
  errorLabel,
  generatedLabel,
  isError,
  isLoading,
  loadingLabel,
  locale,
  metricLabels,
  openDetailLabel,
  openWorkspaceLabel,
  templateUsedLabel,
  title,
  warningCountLabel,
}: ReportsDashboardEntryProps) {
  const summary = artifact ? buildReportArtifactSummary(artifact) : null;

  return (
    <div className="rounded-[8px] border border-white/90 bg-white/[0.92] p-5 shadow-[var(--shadow-card)]">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h2 className="text-lg font-extrabold text-[color:var(--ink)]">{title}</h2>
          <p className="mt-1 text-sm font-semibold text-[color:var(--muted)]">{description}</p>
        </div>
        {artifact ? (
          <StatusBadge tone={getReportVerificationTone(artifact.verification_status)}>
            {artifact.verification_status}
          </StatusBadge>
        ) : null}
      </div>

      {isLoading ? (
        <div className="mt-5 rounded-[8px] bg-[#f7f9ff] p-4 text-sm font-bold text-[color:var(--muted)]">
          {loadingLabel}
        </div>
      ) : isError ? (
        <div className="mt-5 rounded-[8px] border border-rose-200 bg-rose-50/70 p-4">
          <p className="text-sm font-bold text-rose-700">{errorLabel}</p>
          <div className="mt-4">
            <Button asChild variant="outline">
              <Link to="/app/artifacts/reports">{openWorkspaceLabel}</Link>
            </Button>
          </div>
        </div>
      ) : artifact && summary ? (
        <div className="mt-5 space-y-4 rounded-[8px] bg-[#f7f9ff] p-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <p className="text-base font-extrabold text-[color:var(--ink)]">
                {artifact.period_key} · {formatReportLabel(artifact.report_type)}
              </p>
              <p className="mt-1 text-sm font-semibold text-[color:var(--muted)]">
                {formatReportLabel(artifact.source_mode)} · v{artifact.version_no}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button asChild size="sm" variant="outline">
                <Link to="/app/artifacts/reports">{openWorkspaceLabel}</Link>
              </Button>
              <Button asChild size="sm" variant="outline">
                <Link to={`/app/artifacts/reports/${artifact.id}`}>{openDetailLabel}</Link>
              </Button>
            </div>
          </div>

          <div className="grid gap-3 md:grid-cols-3">
            {summary.metrics.map((metric) => (
              <div className="rounded-[8px] border border-white/90 bg-white px-4 py-3" key={metric.key}>
                <p className="text-xs font-extrabold uppercase tracking-[0.12em] text-[color:var(--muted)]">
                  {metricLabels[metric.key]}
                </p>
                <p className="mt-2 text-lg font-extrabold text-[color:var(--ink)]">
                  {formatMinorCurrency(metric.valueMinor, "EUR", locale)}
                </p>
              </div>
            ))}
          </div>

          <dl className="grid gap-3 sm:grid-cols-3">
            <div>
              <dt className="text-xs font-semibold uppercase text-[color:var(--muted)]">{templateUsedLabel}</dt>
              <dd className="mt-1 text-sm font-bold text-[color:var(--ink)]">{formatReportLabel(artifact.template_used)}</dd>
            </div>
            <div>
              <dt className="text-xs font-semibold uppercase text-[color:var(--muted)]">{warningCountLabel}</dt>
              <dd className="mt-1 text-sm font-bold text-[color:var(--ink)]">{String(summary.warningCount)}</dd>
            </div>
            <div>
              <dt className="text-xs font-semibold uppercase text-[color:var(--muted)]">{generatedLabel}</dt>
              <dd className="mt-1 text-sm font-bold text-[color:var(--ink)]">
                {artifact.generated_at ? formatArtifactTimestamp(artifact.generated_at, locale) : "—"}
              </dd>
            </div>
          </dl>
        </div>
      ) : (
        <div className="mt-5 rounded-[8px] bg-[#f7f9ff] p-4">
          <p className="text-sm font-bold text-[color:var(--muted)]">{emptyLabel}</p>
          <div className="mt-4">
            <Button asChild variant="outline">
              <Link to="/app/artifacts/reports">{openWorkspaceLabel}</Link>
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

function formatArtifactTimestamp(value: string, locale: string) {
  // AI 编辑注释：dashboard 入口只需要一个紧凑时间戳，用于表达“这张最新报表是什么时候生成的”，
  // 这里接受 locale 入参而不是固定英语格式，避免首页入口和报表详情页出现不同语言的时间口径。
  return new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}
