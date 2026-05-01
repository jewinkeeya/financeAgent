import { Link } from "react-router-dom";
import { Badge, Button } from "@keeya/ui";

import type { ProjectTranslator } from "@/i18n/translator";
import type {
  PendingInboxRow,
  PendingQueueSection,
  PendingSummaryCard,
} from "@/lib/task-inbox-view-model";

type TaskQueueContentProps = {
  errorMessage?: string;
  isError: boolean;
  isLoading: boolean;
  queueSections: PendingQueueSection[];
  rows: PendingInboxRow[];
  showSummaryCards: boolean;
  summaryCards: PendingSummaryCard[];
  t: ProjectTranslator;
};

const TASK_QUEUE_SKELETON_BLOCK_CLASS_NAME = "animate-pulse rounded-[8px] bg-[#e8edf7]";

export function shouldShowTaskQueueSummaryCards(role: string | null) {
  // AI 编辑注释：Pending 与 Approvals 拆分后，Pending 不再展示 approval-aware summary。
  // 这里保留函数名给 TaskInboxPage 复用，但所有角色都返回 false，
  // 避免空队列或 skeleton 顶部继续出现 Total / Approval / Other 三块旧统计。
  void role;
  return false;
}

export function TaskQueueContent({
  errorMessage = "",
  isError,
  isLoading,
  queueSections,
  rows,
  showSummaryCards,
  summaryCards,
  t,
}: TaskQueueContentProps) {
  if (isLoading) {
    return renderTaskQueueSkeleton(t, showSummaryCards);
  }

  if (isError) {
    return (
      <section className="overflow-hidden rounded-[8px] border border-white/90 bg-white/[0.92] shadow-[var(--shadow-card)]">
        <TaskQueueStateBlock
          description={`${t("states.errorDescription")} ${errorMessage}`.trim()}
          title={t("states.errorTitle")}
        />
      </section>
    );
  }

  if (rows.length === 0) {
    return (
      <>
        {/* AI 编辑注释：空态仍然复用队列表格外壳，表达“Pending 已加载但当前无任务”。
            Pending 与 Approvals 分离后，顶部旧 summary 会保持为空；这里保留渲染条件，
            是为了兼容将来如果新增非审批任务统计时，不需要重写空态结构。 */}
        {summaryCards.length > 0 ? <TaskQueueSummaryStrip cards={summaryCards} t={t} /> : null}
        <TaskQueueEmptyTable t={t} />
      </>
    );
  }

  return (
    <>
      {summaryCards.length > 0 ? <TaskQueueSummaryStrip cards={summaryCards} t={t} /> : null}
      {queueSections.map((section) => (
        <TaskQueueList key={section.id} section={section} t={t} />
      ))}
    </>
  );
}

function TaskQueueEmptyTable({ t }: { t: ProjectTranslator }) {
  return (
    <section className="overflow-hidden rounded-[8px] border border-white/90 bg-white/[0.92] shadow-[var(--shadow-card)]">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[720px] text-left text-sm">
          <thead className="border-b border-[color:var(--line)] text-xs font-extrabold text-[color:var(--muted)]">
            <tr>
              <th className="px-5 py-4">{t("table.priority")}</th>
              <th className="px-5 py-4">{t("table.task")}</th>
              <th className="px-5 py-4">{t("table.reason")}</th>
              <th className="px-5 py-4">{t("table.owner")}</th>
              <th className="px-5 py-4">{t("table.action")}</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td className="px-5 py-10 text-center" colSpan={5}>
                {/* AI 编辑注释：P07 Pending 的空态仍然表达“队列已加载但当前无可处理行”。
                    文案继续复用原有 i18n 键，不新增翻译；视觉上放进表格 body 的居中空行，
                    避免用户把它理解成表头外侧的一段独立说明或页面左上角残留内容。 */}
                <div aria-live="polite" className="mx-auto flex min-h-[360px] max-w-md flex-col items-center justify-center">
                  <h2 className="text-base font-extrabold text-[color:var(--ink)]">
                    {t("states.emptyTitle")}
                  </h2>
                  <p className="mt-2 text-sm font-semibold leading-6 text-[color:var(--muted)]">
                    {t("states.emptyDescription")}
                  </p>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  );
}

function TaskQueueSummaryStrip({
  cards,
  t,
}: {
  cards: PendingSummaryCard[];
  t: ProjectTranslator;
}) {
  return (
    <section className="task-queue-summary-container" aria-label={t("summary.title")}>
      <div className="task-queue-summary-grid">
        {cards.map((item) => (
          <article
            className="task-queue-summary-card rounded-[8px] border border-white/90 bg-white/[0.84] p-5 shadow-[0_16px_36px_rgba(56,86,151,0.08)]"
            key={item.id}
          >
            {/* AI 编辑注释：这个 summary strip 是 Pending 与 Teams 共用的任务总览层。
                两端都必须看到同一套“总数 / 审批单 / 其他”统计口径。
                这次按用户反馈把第二行解释性文案移除，只保留标题和数字，避免顶部卡片
                在空态时显得冗长；统计含义仍由同一套 summaryCards 数据提供。 */}
            <div className="flex min-h-[72px] items-end justify-between gap-4">
              <div className="self-start">
                <p className="text-sm font-bold text-[color:var(--muted)]">{t(item.labelKey)}</p>
              </div>
              <p
                className={`text-right text-3xl font-extrabold ${getTaskQueueSummaryCardCountClassName(item.id)}`}
              >
                {item.count}
              </p>
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}

function TaskQueueList({
  section,
  t,
}: {
  section: PendingQueueSection;
  t: ProjectTranslator;
}) {
  return (
    <section className="overflow-hidden rounded-[8px] border border-white/90 bg-white/[0.92] shadow-[var(--shadow-card)]">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[720px] text-left text-sm">
          <thead className="border-b border-[color:var(--line)] text-xs font-extrabold text-[color:var(--muted)]">
            <tr>
              <th className="px-5 py-4">{t("table.priority")}</th>
              <th className="px-5 py-4">{t("table.task")}</th>
              <th className="px-5 py-4">{t("table.reason")}</th>
              <th className="px-5 py-4">{t("table.owner")}</th>
              <th className="px-5 py-4">{t("table.action")}</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[color:var(--line)]">
            {section.rows.map((row) => (
              <tr key={row.id}>
                <td className="px-5 py-4">
                  <Badge variant={getTaskQueuePriorityBadgeVariant(row.priorityKey)}>
                    {t(row.priorityKey)}
                  </Badge>
                </td>
                <td className="px-5 py-4 align-top">
                  <p className="text-sm font-extrabold text-[color:var(--ink)]">{row.typeLabel}</p>
                  <p className="mt-1 text-sm font-bold text-[color:var(--muted)]">
                    {row.objectTypeLabel}
                  </p>
                  <p className="mt-2 text-sm font-bold text-[color:var(--ink)]">{row.objectLabel}</p>
                </td>
                <td className="px-5 py-4 font-semibold leading-6 text-[color:var(--muted)]">
                  {row.description}
                </td>
                <td className="px-5 py-4 text-sm font-bold text-[color:var(--muted)]">
                  <p>{row.assigneeLabel}</p>
                </td>
                <td className="px-5 py-4">
                  {/* AI 编辑注释：列表页无论运行在 desktop 还是 Teams，只承担“分拣并打开详情”的职责。
                      真正动作仍统一下沉到详情页，避免两端在列表行里长出不同的快捷操作分支。 */}
                  <Button asChild size="sm" type="button" variant="outline">
                    <Link to={row.href}>{t(row.actionLabelKey)}</Link>
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function TaskQueueStateBlock({
  description,
  title,
}: {
  description: string;
  title: string;
}) {
  return (
    <div className="p-4" aria-live="polite">
      <h2 className="text-base font-extrabold text-[color:var(--ink)]">{title}</h2>
      <p className="mt-2 text-sm font-semibold leading-6 text-[color:var(--muted)]">{description}</p>
    </div>
  );
}

function renderTaskQueueSkeleton(t: ProjectTranslator, showSummaryCards: boolean) {
  const summaryCards = Array.from({ length: 3 }, (_, index) => index);
  const queueRows = Array.from({ length: 5 }, (_, index) => index);

  return (
    <div aria-busy={true} aria-live="polite" className="space-y-4">
      <span className="sr-only">{t("states.loadingTitle")}</span>
      {showSummaryCards ? (
        <section className="task-queue-summary-container">
          <div className="task-queue-summary-grid">
            {summaryCards.map((index) => (
              <article
                className="task-queue-summary-card rounded-[8px] border border-white/90 bg-white/[0.92] p-5 shadow-[var(--shadow-card)]"
                key={`task-queue-summary-skeleton-${index}`}
              >
                <div className="flex items-center justify-between gap-4">
                  <div className="space-y-2">
                    <div className={`${TASK_QUEUE_SKELETON_BLOCK_CLASS_NAME} h-4 w-24`} />
                    <div className={`${TASK_QUEUE_SKELETON_BLOCK_CLASS_NAME} h-3 w-36`} />
                  </div>
                  <div className={`${TASK_QUEUE_SKELETON_BLOCK_CLASS_NAME} h-10 w-16`} />
                </div>
              </article>
            ))}
          </div>
      </section>
      ) : null}

      <section className="overflow-hidden rounded-[8px] border border-white/90 bg-white/[0.92] shadow-[var(--shadow-card)]">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[720px] text-left text-sm">
            <thead className="border-b border-[color:var(--line)] text-xs font-extrabold text-[color:var(--muted)]">
              <tr>
                {Array.from({ length: 5 }, (_, index) => (
                  <th className="px-5 py-4" key={`task-queue-table-head-skeleton-${index}`}>
                    <div className={`${TASK_QUEUE_SKELETON_BLOCK_CLASS_NAME} h-4 w-20`} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-[color:var(--line)]">
              {queueRows.map((rowIndex) => (
                <tr key={`task-queue-table-row-skeleton-${rowIndex}`}>
                  <td className="px-5 py-4">
                    <div className={`${TASK_QUEUE_SKELETON_BLOCK_CLASS_NAME} h-7 w-20 rounded-full`} />
                  </td>
                  <td className="px-5 py-4">
                    <div className={`${TASK_QUEUE_SKELETON_BLOCK_CLASS_NAME} h-4 w-28`} />
                    <div className={`${TASK_QUEUE_SKELETON_BLOCK_CLASS_NAME} mt-2 h-3 w-20`} />
                    <div className={`${TASK_QUEUE_SKELETON_BLOCK_CLASS_NAME} mt-3 h-4 w-40`} />
                  </td>
                  <td className="px-5 py-4">
                    <div className={`${TASK_QUEUE_SKELETON_BLOCK_CLASS_NAME} h-4 w-full`} />
                    <div className={`${TASK_QUEUE_SKELETON_BLOCK_CLASS_NAME} mt-2 h-4 w-3/4`} />
                  </td>
                  <td className="px-5 py-4">
                    <div className={`${TASK_QUEUE_SKELETON_BLOCK_CLASS_NAME} h-4 w-20`} />
                  </td>
                  <td className="px-5 py-4">
                    <div className={`${TASK_QUEUE_SKELETON_BLOCK_CLASS_NAME} h-8 w-20`} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

function getTaskQueuePriorityBadgeVariant(priorityKey: PendingInboxRow["priorityKey"]) {
  if (priorityKey === "priority.high") {
    return "warning";
  }
  if (priorityKey === "priority.medium") {
    return "default";
  }
  return "success";
}

function getTaskQueueSummaryCardCountClassName(cardId: PendingSummaryCard["id"]) {
  if (cardId === "approvals") {
    return "text-[#b85c00]";
  }
  if (cardId === "others") {
    return "text-[#0d5f8f]";
  }
  return "text-[color:var(--ink)]";
}
