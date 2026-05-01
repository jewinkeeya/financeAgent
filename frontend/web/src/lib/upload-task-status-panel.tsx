import { Badge } from "@keeya/ui";

import type { ProjectTranslator } from "@/i18n/translator";
import type { UploadTaskFlowState } from "@/lib/upload-task-flow";
import { buildUploadTaskStatusView } from "@/lib/upload-task-status-view";

export function UploadTaskStatusPanel({
  state,
  t,
}: {
  state: UploadTaskFlowState;
  t: ProjectTranslator;
}) {
  const view = buildUploadTaskStatusView(state, t);

  return (
    <section className="rounded-[8px] border border-white/90 bg-white/[0.92] p-5 shadow-[var(--shadow-card)]">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs font-extrabold uppercase tracking-[0.16em] text-[color:var(--muted)]">
            {view.queueTitle}
          </p>
          <h2 className="mt-2 text-lg font-extrabold text-[color:var(--ink)]">{view.title}</h2>
        </div>
        <Badge variant={view.badgeVariant}>{view.phaseLabel}</Badge>
      </div>

      {view.idleDescription ? (
        <p className="mt-4 text-sm font-semibold leading-6 text-[color:var(--muted)]">{view.idleDescription}</p>
      ) : null}

      {view.errorMessage ? (
        <div className="mt-4 rounded-[8px] border border-red-100 bg-red-50 p-4 text-sm font-bold leading-6 text-red-800">
          {view.errorMessage}
        </div>
      ) : null}

      {view.longRunningMessage ? (
        <div className="mt-4 rounded-[8px] border border-amber-100 bg-amber-50 p-4 text-sm font-bold leading-6 text-amber-900">
          {view.longRunningMessage}
        </div>
      ) : null}

      {view.detailRows.length > 0 ? (
        <dl className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {view.detailRows.map(([label, value]) => (
            <div className="rounded-[8px] bg-[#f0f4ff] p-4" key={label}>
              <dt className="text-xs font-extrabold text-[color:var(--muted)]">{label}</dt>
              <dd className="mt-2 break-words text-sm font-extrabold leading-5 text-[color:var(--ink)]">{value}</dd>
            </div>
          ))}
        </dl>
      ) : null}

      {state.message ? (
        <p className="mt-4 text-sm font-semibold leading-6 text-[color:var(--muted)]">{state.message}</p>
      ) : null}
    </section>
  );
}
