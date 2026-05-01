import { Badge } from "@keeya/ui";
import type { ReportArtifactContract, ReportExportFileContract, ReportIssueContract } from "@keeya/contracts";

import type { ReportOwnerReviewChecklist } from "@/lib/reports-api";
import { formatReportLabel, getReportVerificationTone } from "@/lib/reports-display";

type ReportDetailSidebarProps = {
  artifact: ReportArtifactContract;
  exports: ReportExportFileContract[];
  exportFilesLabel: string;
  generatedLabel: string;
  locale: string;
  noExportsLabel: string;
  ownerReviewChecklist: ReportOwnerReviewChecklist | null;
  ownerReviewLabels: {
    markedUndeliverable: string;
    pendingReview: string;
    reviewPassed: string;
    title: string;
  };
  reviewSidebarTitle: string;
  sourceModeLabel: string;
  strictModeLabel: string;
  templateUsedLabel: string;
  traceReferencesLabel: string;
  warningLabel: string;
};

export function ReportDetailSidebar({
  artifact,
  exports,
  exportFilesLabel,
  generatedLabel,
  locale,
  noExportsLabel,
  ownerReviewChecklist,
  ownerReviewLabels,
  reviewSidebarTitle,
  sourceModeLabel,
  strictModeLabel,
  templateUsedLabel,
  traceReferencesLabel,
  warningLabel,
}: ReportDetailSidebarProps) {
  const issues = [...artifact.errors, ...artifact.warnings];

  return (
    <aside className="space-y-4">
      <section className="rounded-[8px] border border-white/90 bg-white/[0.96] p-5 shadow-[0_18px_42px_rgba(35,57,104,0.10)]">
        <p className="text-base font-black text-[color:var(--ink)]">{reviewSidebarTitle}</p>
      </section>

      <section className="rounded-[8px] border border-white/90 bg-white/[0.94] p-5 shadow-[0_18px_42px_rgba(35,57,104,0.10)]">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-[11px] font-black uppercase tracking-[0.22em] text-[color:var(--muted)]">
            {generatedLabel}
          </p>
          <Badge variant={getReportVerificationTone(artifact.verification_status)}>
            {artifact.verification_status}
          </Badge>
        </div>
        <div className="mt-4 grid gap-3 sm:grid-cols-2">
          <DetailRow label={sourceModeLabel} value={formatReportLabel(artifact.source_mode)} />
          <DetailRow label={templateUsedLabel} value={formatReportLabel(artifact.template_used)} />
          <DetailRow label={strictModeLabel} value={artifact.strict_mode ? "true" : "false"} />
          <DetailRow label={generatedLabel} value={artifact.generated_at ? formatArtifactTimestamp(artifact.generated_at, locale) : "—"} />
        </div>
      </section>

      <section className="rounded-[8px] border border-amber-100 bg-[linear-gradient(135deg,#fff8e8_0%,#fffdf8_100%)] p-5 shadow-[0_18px_42px_rgba(166,116,33,0.10)]">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-[11px] font-black uppercase tracking-[0.22em] text-amber-800">
            {warningLabel}
          </p>
          {issues.length ? (
            <span className="rounded-full bg-white px-3 py-1 text-xs font-black text-amber-800 shadow-sm">
              {issues.length}
            </span>
          ) : null}
        </div>
        {issues.length ? (
          <div className="mt-4 grid gap-3">
            {issues.map((issue, index) => (
              // AI 编辑注释：warning/error 可能来自多个 artifact checker，code/message 也可能重复。
              // key 追加 index 只保证 React 渲染稳定，不改变后端返回的风险语义。
              <IssueCard issue={issue} key={`${issue.code}:${issue.message}:${index}`} />
            ))}
          </div>
        ) : (
          <p className="mt-4 text-sm font-bold text-[color:var(--muted)]">—</p>
        )}
        {artifact.disclaimer ? (
          <p className="mt-4 rounded-[8px] bg-white/78 px-4 py-3 text-sm font-bold leading-6 text-[color:var(--muted)] shadow-sm">
            {artifact.disclaimer}
          </p>
        ) : null}
      </section>

      {ownerReviewChecklist ? (
        <section className="rounded-[8px] border border-white/90 bg-white/[0.94] p-5 shadow-[0_18px_42px_rgba(35,57,104,0.10)]">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-[11px] font-black uppercase tracking-[0.22em] text-[color:var(--muted)]">
              {ownerReviewLabels.title}
            </p>
            <Badge>{readOwnerReviewStateLabel(ownerReviewChecklist.review_state, ownerReviewLabels)}</Badge>
          </div>
          <div className="mt-4 grid gap-3">
            {ownerReviewChecklist.items.map((item) => (
              <div className="rounded-[8px] bg-[color:var(--surface)] p-4" key={item.item_id}>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={readIssueTone(item.severity)}>{item.severity}</Badge>
                  <p className="text-sm font-black text-[color:var(--ink)]">{formatReportLabel(item.code)}</p>
                </div>
                <p className="mt-2 text-sm font-semibold leading-6 text-[color:var(--muted)]">
                  {item.message}
                </p>
              </div>
            ))}
          </div>
        </section>
      ) : null}

      <section className="rounded-[8px] border border-white/90 bg-white/[0.94] p-5 shadow-[0_18px_42px_rgba(35,57,104,0.10)]">
        <p className="text-[11px] font-black uppercase tracking-[0.22em] text-[color:var(--muted)]">{traceReferencesLabel}</p>
        {artifact.trace_refs.length ? (
          <div className="mt-4 flex flex-wrap gap-2">
            {artifact.trace_refs.map((trace) => (
              <Badge key={`${trace.ref_type}:${trace.ref_id}`}>
                {formatReportLabel(trace.ref_type)}: {trace.label ?? trace.ref_id}
              </Badge>
            ))}
          </div>
        ) : (
          <p className="mt-4 text-sm font-bold text-[color:var(--muted)]">—</p>
        )}
      </section>

      <section className="rounded-[8px] border border-white/90 bg-white/[0.94] p-5 shadow-[0_18px_42px_rgba(35,57,104,0.10)]">
        <p className="text-[11px] font-black uppercase tracking-[0.22em] text-[color:var(--muted)]">{exportFilesLabel}</p>
        {exports.length ? (
          <div className="mt-4 grid gap-3">
            {exports.map((file) => (
              <div className="rounded-[8px] bg-[#f0f4ff] p-4" key={file.export_id}>
                <p className="text-sm font-black text-[color:var(--ink)]">{file.file_name}</p>
                <p className="mt-1 text-xs font-bold text-[color:var(--muted)]">{file.mime_type}</p>
                <p className="mt-2 break-all text-xs font-semibold text-[color:var(--muted)]">
                  {file.storage_key ?? noExportsLabel}
                </p>
              </div>
            ))}
          </div>
        ) : (
          <p className="mt-4 text-sm font-bold text-[color:var(--muted)]">{noExportsLabel}</p>
        )}
      </section>
    </aside>
  );
}

function IssueCard({ issue }: { issue: ReportIssueContract }) {
  return (
    <div className="rounded-[8px] border border-white/80 bg-white/78 p-4 shadow-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={readIssueTone(issue.severity)}>{issue.severity || "WARN"}</Badge>
        <p className="text-sm font-black text-[color:var(--ink)]">{formatReportLabel(issue.code)}</p>
      </div>
      <p className="mt-2 text-sm font-bold leading-6 text-[color:var(--muted)]">{issue.message}</p>
    </div>
  );
}

function DetailRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-[8px] bg-[color:var(--surface)] px-4 py-3">
      <p className="text-[10px] font-black uppercase tracking-[0.18em] text-[color:var(--muted)]">{label}</p>
      <p className="mt-1 break-words text-sm font-black text-[color:var(--ink)]">{value}</p>
    </div>
  );
}

function readOwnerReviewStateLabel(
  state: ReportOwnerReviewChecklist["review_state"],
  labels: ReportDetailSidebarProps["ownerReviewLabels"],
) {
  // AI 编辑注释：老板端复核状态只来自后端 checklist 的只读结果。
  // 前端只把状态映射成文案，不根据按钮或本地判断修改 finalize / deliverable 语义。
  if (state === "review_passed") {
    return labels.reviewPassed;
  }
  if (state === "marked_undeliverable") {
    return labels.markedUndeliverable;
  }
  return labels.pendingReview;
}

function readIssueTone(severity: string | null | undefined) {
  const normalized = String(severity ?? "").toUpperCase();
  if (normalized === "PASS") {
    return "success" as const;
  }
  if (normalized === "FAIL" || normalized === "ERROR") {
    return "destructive" as const;
  }
  return "warning" as const;
}

function formatArtifactTimestamp(value: string, locale: string) {
  // AI 编辑注释：详情侧栏需要显示单个 artifact 的生成时间，
  // 这里保留 locale-aware 格式，确保列表内详情和独立详情路由不会出现不同语言的时间显示。
  return new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}
