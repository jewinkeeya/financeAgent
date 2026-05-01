import { Link } from "react-router-dom";
import { Badge, Button } from "@keeya/ui";

import type { ProjectTranslator } from "@/i18n/translator";
import type { TeamsInboxRow, TeamsInboxSection } from "@/lib/task-inbox-view-model";

type TeamsTaskListProps = {
  errorMessage?: string;
  isError: boolean;
  isLoading: boolean;
  sections: TeamsInboxSection[];
  t: ProjectTranslator;
};

const TEAMS_TASK_SKELETON_BLOCK_CLASS_NAME = "animate-pulse rounded-[8px] bg-[#e8edf7]";

export function TeamsTaskList({
  errorMessage = "",
  isError,
  isLoading,
  sections,
  t,
}: TeamsTaskListProps) {
  if (isLoading) {
    return renderTeamsTaskListSkeleton(t);
  }

  if (isError) {
    return (
      <section className="overflow-hidden rounded-[8px] border border-white/90 bg-white/[0.92] shadow-[var(--shadow-card)]">
        <TeamsTaskStateBlock
          description={`${t("errorDescription")} ${errorMessage}`.trim()}
          title={t("errorTitle")}
        />
      </section>
    );
  }

  if (sections.length === 0) {
    return (
      <section className="overflow-hidden rounded-[8px] border border-white/90 bg-white/[0.92] shadow-[var(--shadow-card)]">
        <TeamsTaskStateBlock
          description={t("emptyDescription")}
          title={t("emptyTitle")}
        />
      </section>
    );
  }

  return (
    <div className="space-y-4">
      {sections.map((section) => (
        <TeamsTaskSection key={section.id} section={section} t={t} />
      ))}
    </div>
  );
}

function TeamsTaskSection({
  section,
  t,
}: {
  section: TeamsInboxSection;
  t: ProjectTranslator;
}) {
  return (
    <section className="overflow-hidden rounded-[8px] border border-white/90 bg-white/[0.92] shadow-[var(--shadow-card)]">
      <div className="border-b border-[color:var(--line)] px-5 py-4">
        <h2 className="text-base font-extrabold text-[color:var(--ink)]">{t(section.titleKey)}</h2>
        <p className="mt-1 text-sm font-semibold leading-6 text-[color:var(--muted)]">
          {t(section.descriptionKey)}
        </p>
      </div>
      <div className="divide-y divide-[color:var(--line)]">
        {section.rows.map((row) => (
          <TeamsTaskRow key={`${section.id}-${row.href}-${row.code}`} row={row} t={t} />
        ))}
      </div>
    </section>
  );
}

function TeamsTaskRow({
  row,
  t,
}: {
  row: TeamsInboxRow;
  t: ProjectTranslator;
}) {
  return (
    <article className="flex flex-col gap-4 px-5 py-4 sm:flex-row sm:items-start sm:justify-between">
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-sm font-extrabold text-[color:var(--ink)]">{row.code}</p>
          <Badge variant={row.statusTone}>{t(row.statusKey)}</Badge>
        </div>
        <p className="mt-2 text-sm font-bold leading-6 text-[color:var(--ink)]">{row.detail}</p>
        <p className="mt-2 text-sm font-semibold leading-6 text-[color:var(--muted)]">{row.meta}</p>
      </div>
      <div className="shrink-0">
        {/* AI 编辑注释：Teams 列表页只承接“看见当前状态并打开详情”的职责。
            无论任务当前是可操作、跟踪中还是已完成，真正动作都继续落在详情页，
            避免列表行再长出与 desktop Pending 不一致的快捷动作分支。 */}
        <Button asChild size="sm" type="button" variant="outline">
          <Link to={row.href}>{t("openTask")}</Link>
        </Button>
      </div>
    </article>
  );
}

function TeamsTaskStateBlock({ description, title }: { description: string; title: string }) {
  return (
    <div className="p-4" aria-live="polite">
      <h2 className="text-base font-extrabold text-[color:var(--ink)]">{title}</h2>
      <p className="mt-2 text-sm font-semibold leading-6 text-[color:var(--muted)]">{description}</p>
    </div>
  );
}

function renderTeamsTaskListSkeleton(t: ProjectTranslator) {
  const sectionIndexes = Array.from({ length: 2 }, (_, index) => index);
  const rowIndexes = Array.from({ length: 3 }, (_, index) => index);

  return (
    <div aria-busy={true} aria-live="polite" className="space-y-4">
      <span className="sr-only">{t("loadingTitle")}</span>
      {sectionIndexes.map((sectionIndex) => (
        <section
          className="overflow-hidden rounded-[8px] border border-white/90 bg-white/[0.92] shadow-[var(--shadow-card)]"
          key={`teams-task-list-skeleton-${sectionIndex}`}
        >
          <div className="border-b border-[color:var(--line)] px-5 py-4">
            <div className={`${TEAMS_TASK_SKELETON_BLOCK_CLASS_NAME} h-4 w-28`} />
            <div className={`${TEAMS_TASK_SKELETON_BLOCK_CLASS_NAME} mt-2 h-3 w-52`} />
          </div>
          <div className="divide-y divide-[color:var(--line)]">
            {rowIndexes.map((rowIndex) => (
              <div
                className="flex flex-col gap-4 px-5 py-4 sm:flex-row sm:items-start sm:justify-between"
                key={`teams-task-row-skeleton-${sectionIndex}-${rowIndex}`}
              >
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <div className={`${TEAMS_TASK_SKELETON_BLOCK_CLASS_NAME} h-4 w-20`} />
                    <div className={`${TEAMS_TASK_SKELETON_BLOCK_CLASS_NAME} h-7 w-24 rounded-full`} />
                  </div>
                  <div className={`${TEAMS_TASK_SKELETON_BLOCK_CLASS_NAME} mt-3 h-4 w-3/4`} />
                  <div className={`${TEAMS_TASK_SKELETON_BLOCK_CLASS_NAME} mt-2 h-4 w-1/2`} />
                </div>
                <div className={`${TEAMS_TASK_SKELETON_BLOCK_CLASS_NAME} h-8 w-20`} />
              </div>
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}
