import { Badge } from "@keeya/ui";
import type { ReportArtifactContract } from "@keeya/contracts";

import { StatusBadge } from "@/components/workspace/status-badge";
import {
  buildReportArtifactSummary,
  formatMinorCurrency,
  formatReportLabel,
  getReportVerificationTone,
  type ReportArtifactSummaryMetricKey,
  type ReportSectionCard,
} from "@/lib/reports-display";

type ReportsSelectionPanelProps = {
  artifact: ReportArtifactContract | null;
  currentSelectionLabel: string;
  emptySelectionLabel: string;
  exportFormatsLabel: string;
  generatedLabel: string;
  locale: string;
  metricLabels: Record<ReportArtifactSummaryMetricKey, string>;
  noSectionsLabel: string;
  previewCards: ReportSectionCard[];
  reportSectionsLabel: string;
  reviewWorkspaceLabel: string;
  selectionSummaryLabel: string;
  sourceModeLabel: string;
  templateUsedLabel: string;
  traceReferencesLabel: string;
  warningCountLabel: string;
};

export function ReportsSelectionPanel({
  artifact,
  currentSelectionLabel,
  emptySelectionLabel,
  exportFormatsLabel,
  generatedLabel,
  locale,
  metricLabels,
  noSectionsLabel,
  previewCards,
  reportSectionsLabel,
  reviewWorkspaceLabel,
  selectionSummaryLabel,
  sourceModeLabel,
  templateUsedLabel,
  traceReferencesLabel,
  warningCountLabel,
}: ReportsSelectionPanelProps) {
  if (!artifact) {
    return (
      <aside className="space-y-4 rounded-[8px] border border-white/90 bg-white/[0.92] p-5 shadow-[var(--shadow-card)]">
        <div>
          <p className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">{reviewWorkspaceLabel}</p>
          <h2 className="mt-2 text-lg font-extrabold text-[color:var(--ink)]">{selectionSummaryLabel}</h2>
        </div>
        <p className="text-sm font-semibold leading-6 text-[color:var(--muted)]">{emptySelectionLabel}</p>
      </aside>
    );
  }

  const summary = buildReportArtifactSummary(artifact);

  return (
    <aside className="space-y-4 rounded-[8px] border border-white/90 bg-white/[0.92] p-5 shadow-[var(--shadow-card)]">
      <div className="space-y-3">
        <p className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">{reviewWorkspaceLabel}</p>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="text-lg font-extrabold text-[color:var(--ink)]">{currentSelectionLabel}</h2>
            <p className="mt-1 text-sm font-semibold text-[color:var(--muted)]">
              {artifact.period_from} - {artifact.period_to}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge>{`v${artifact.version_no}`}</Badge>
            <StatusBadge tone={getReportVerificationTone(artifact.verification_status)}>
              {artifact.verification_status}
            </StatusBadge>
          </div>
        </div>
      </div>

      <section className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/55 p-4">
        <h3 className="text-sm font-extrabold text-[color:var(--ink)]">{selectionSummaryLabel}</h3>
        <div className="mt-4 grid gap-3">
          {summary.metrics.map((metric) => (
            <div className="flex items-center justify-between gap-3" key={metric.key}>
              <span className="text-sm font-semibold text-[color:var(--muted)]">{metricLabels[metric.key]}</span>
              <span className="text-sm font-extrabold text-[color:var(--ink)]">
                {formatMinorCurrency(metric.valueMinor, "EUR", locale)}
              </span>
            </div>
          ))}
        </div>
      </section>

      <section className="rounded-[8px] border border-[color:var(--line)] bg-white p-4">
        <div className="grid gap-3 sm:grid-cols-2">
          <DetailRow label={sourceModeLabel} value={formatReportLabel(artifact.source_mode)} />
          <DetailRow label={templateUsedLabel} value={formatReportLabel(artifact.template_used)} />
          <DetailRow label={warningCountLabel} value={String(summary.warningCount)} />
          <DetailRow label={traceReferencesLabel} value={String(artifact.trace_refs.length)} />
          <DetailRow label={exportFormatsLabel} value={summary.exportFormats.join(" · ") || "—"} />
          <DetailRow label={generatedLabel} value={artifact.generated_at ? formatArtifactTimestamp(artifact.generated_at, locale) : "—"} />
        </div>
        {artifact.disclaimer ? (
          <p className="mt-4 rounded-[8px] bg-[color:var(--surface)] px-4 py-3 text-sm font-semibold leading-6 text-[color:var(--muted)]">
            {artifact.disclaimer}
          </p>
        ) : null}
      </section>

      <section className="rounded-[8px] border border-[color:var(--line)] bg-white p-4">
        <div className="flex items-center justify-between gap-3">
          <h3 className="text-sm font-extrabold text-[color:var(--ink)]">{reportSectionsLabel}</h3>
          <Badge>{String(previewCards.length)}</Badge>
        </div>
        {previewCards.length ? (
          <div className="mt-4 space-y-4">
            {previewCards.map((card) => (
              <div className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/55 p-4" key={card.id}>
                <p className="text-sm font-extrabold text-[color:var(--ink)]">{card.title}</p>
                <div className="mt-3 space-y-2">
                  {card.rows.slice(0, 4).map((row) => (
                    <div className="flex items-center justify-between gap-3" key={row.id}>
                      <span className={row.bold ? "text-sm font-extrabold text-[color:var(--ink)]" : "text-sm font-semibold text-[color:var(--ink)]"}>
                        {row.label}
                      </span>
                      <span className="text-sm font-bold text-[color:var(--muted)]">
                        {formatMinorCurrency(row.values[0], "EUR", locale)}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <p className="mt-4 text-sm font-bold text-[color:var(--muted)]">{noSectionsLabel}</p>
        )}
      </section>
    </aside>
  );
}

function DetailRow({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <p className="text-xs font-semibold uppercase text-[color:var(--muted)]">{label}</p>
      <p className="mt-1 text-sm font-bold text-[color:var(--ink)]">{value}</p>
    </div>
  );
}

function formatArtifactTimestamp(value: string, locale: string) {
  // AI 编辑注释：右侧审阅面板只展示“当前选中报表何时生成”，
  // 这里统一走 locale-aware 的时间格式，避免列表页和右侧面板出现不同语言的时间口径。
  return new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}
