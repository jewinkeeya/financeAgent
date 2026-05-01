import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import { Badge, Button } from "@keeya/ui";

import { useAuth } from "@/auth/auth-provider";
import { ArtifactCatalogHeader } from "@/components/workspace/artifact-catalog-header";
import { ApprovalsWorkspaceTabs } from "@/components/workspace/approvals-workspace-tabs";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import {
  fetchApprovalTickets,
  type ApprovalListScope,
} from "@/lib/approval-api";
import { buildApprovalDetailHref } from "@/lib/approval-routes";
import {
  formatApprovalCurrency,
  formatApprovalLabel,
  formatIsoDateTime,
  getApprovalTone,
  type ApprovalTerminalDecision,
} from "@/lib/approvals-display";
import type {
  ApprovalTicketListItemContract,
  ApprovalTicketListResponseContract,
} from "@keeya/contracts";

type ApprovalListLoadState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ready"; snapshot: ApprovalTicketListResponseContract };

type ApprovalListFilters = {
  page: number;
  pageSize: number;
  scope: ApprovalListScope;
};

const DEFAULT_PAGE_SIZE = 20;
const DEFAULT_FILTERS: ApprovalListFilters = {
  page: 1,
  pageSize: DEFAULT_PAGE_SIZE,
  scope: "action_required",
};
const SKELETON_BLOCK_CLASS_NAME = "animate-pulse rounded-[8px] bg-[#e8edf7]";
const DESKTOP_APPROVALS_LIST_TAB = "approvals";

export default function ApprovalListPage() {
  // AI 编辑注释：desktop `/app/approvals` 现在承担合并后的 Approvals 工作区入口。
  // 审批列表自身仍由 `ApprovalListContent` 负责读取 canonical approval read model；
  // 标题下方的 tabs 只提供 Pending / Approvals 子视图切换，不把任务队列投影混进审批列表。
  return <ApprovalListContent headerAfter={<ApprovalsWorkspaceTabs activeTab={DESKTOP_APPROVALS_LIST_TAB} />} />;
}

export function ApprovalListContent({ headerAfter }: { headerAfter?: ReactNode } = {}) {
  const location = useLocation();
  const locale = useLocale();
  const t = useTranslations("approvalsList");
  const approvalT = useTranslations("approval");
  const { authContext } = useAuth();
  const [loadState, setLoadState] = useState<ApprovalListLoadState>({ status: "loading" });
  const [filters, setFilters] = useState<ApprovalListFilters>(DEFAULT_FILTERS);
  const scopeOptions = useMemo(
    () => [
      // AI 编辑注释：Approvals 工作区首先是“待我处理”的操作入口。
      // Draft is a ticket status, not a separate ownership scope. It belongs
      // under “Created by me”, while `All` 仍保留给回看全量审批单，避免草稿、
      // 已处理和已关闭记录把当前需要处理的审批单淹没。
      { label: t("filters.actionRequired"), value: "action_required" as const },
      { label: t("filters.submittedByMe"), value: "submitted_by_me" as const },
      { label: t("filters.reviewedByMe"), value: "reviewed_by_me" as const },
      { label: t("filters.all"), value: "all" as const },
    ],
    [t],
  );
  const requestOptions = useMemo(
    () => ({
      page: filters.page,
      pageSize: filters.pageSize,
      scope: filters.scope,
    }),
    [filters.page, filters.pageSize, filters.scope],
  );

  useEffect(() => {
    let isMounted = true;

    // AI 编辑注释：Approvals 列表现在读取审批对象 read model。
    // 这样 `All / 待我处理 / 我创建的 / 我审批的` 都由后端按权限和审计日志解释，
    // 前端不再把 Pending 队列的 actionable 投影误当成审批单历史或归档列表。
    async function loadApprovals() {
      try {
        const response = await fetchApprovalTickets(requestOptions);
        if (isMounted) {
          setLoadState({ status: "ready", snapshot: response });
        }
      } catch (error) {
        if (isMounted) {
          setLoadState({ status: "error", message: error instanceof Error ? error.message : "" });
        }
      }
    }

    setLoadState({ status: "loading" });
    void loadApprovals();
    return () => {
      isMounted = false;
    };
  }, [requestOptions]);

  const items = loadState.status === "ready" ? loadState.snapshot.items : [];
  const totalItems = loadState.status === "ready" ? loadState.snapshot.total : 0;
  const currentPage = loadState.status === "ready" ? loadState.snapshot.page : filters.page;
  const totalPages = Math.max(1, Math.ceil(totalItems / filters.pageSize));

  function handleScopeChange(nextScope: ApprovalListScope) {
    setFilters((currentFilters) => ({ ...currentFilters, page: 1, scope: nextScope }));
  }

  function handlePageChange(nextPage: number) {
    setFilters((currentFilters) => ({ ...currentFilters, page: nextPage }));
  }

  // AI 编辑注释：审批列表页会同时复用到 desktop `/app/approvals`、Teams
  // `/teams/approvals` 和当前收口到 approvals 列表的 `/teams/tasks`。详情入口必须
  // 跟随当前 surface 生成，避免 Teams 里点开后又跳回 desktop `/app/*`。
  const approvalDetailBasePath = location.pathname.startsWith("/teams/")
    ? "/teams/approvals"
    : "/app/approvals";

  return (
    <div className="space-y-4">
      <ArtifactCatalogHeader title={t("page.title")} />
      {headerAfter ? headerAfter : null}

      <section className="rounded-[8px] border border-white/90 bg-white/[0.86] p-4 shadow-[var(--shadow-card)]">
        <div className="flex flex-wrap gap-2" aria-label={t("filters.scopeLabel")}>
          {scopeOptions.map((option) => (
            <Button
              key={option.value}
              onClick={() => handleScopeChange(option.value)}
              size="sm"
              type="button"
              variant={filters.scope === option.value ? "toolbarActive" : "toolbar"}
            >
              {option.label}
            </Button>
          ))}
        </div>
      </section>

      <section className="overflow-hidden rounded-[8px] border border-white/90 bg-white/[0.94] shadow-[var(--shadow-card)]">
        {loadState.status === "loading" ? renderApprovalListSkeleton(t) : null}
        {loadState.status === "error" ? (
          <ApprovalListStateBlock
            description={`${t("states.errorDescription")} ${loadState.message}`.trim()}
            title={t("states.errorTitle")}
          />
        ) : null}
        {loadState.status === "ready" && items.length === 0 ? (
          <ApprovalListEmptyTable t={t} />
        ) : null}
        {loadState.status === "ready" && items.length > 0 ? (
          <>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[960px] text-left text-sm">
                <thead className="border-b border-[color:var(--line)] text-xs font-extrabold text-[color:var(--muted)]">
                  <tr>
                    <th className="px-5 py-4">{t("table.approval")}</th>
                    <th className="px-5 py-4">{t("table.status")}</th>
                    <th className="px-5 py-4 text-right">{t("table.amount")}</th>
                    <th className="px-5 py-4">{t("table.purpose")}</th>
                    <th className="px-5 py-4">{t("table.applicant")}</th>
                    <th className="px-5 py-4">{t("table.action")}</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[color:var(--line)]">
                  {items.map((item) => (
                    <ApprovalListRow
                      approvalDetailBasePath={approvalDetailBasePath}
                      currentRole={authContext?.actor.role}
                      item={item}
                      key={item.ticket.id}
                      locale={locale}
                      approvalT={approvalT}
                      t={t}
                    />
                  ))}
                </tbody>
              </table>
            </div>
            <div className="border-t border-[color:var(--line)] bg-white/[0.96] px-5 py-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <p className="text-sm font-semibold text-[color:var(--muted)]">
                  {t("pagination.page")} {currentPage} {t("pagination.of")} {totalPages}
                </p>
                <div className="flex gap-2.5">
                  <Button
                    disabled={currentPage <= 1}
                    onClick={() => handlePageChange(currentPage - 1)}
                    size="sm"
                    type="button"
                    variant="toolbarAction"
                  >
                    {t("pagination.previousPage")}
                  </Button>
                  <Button
                    disabled={currentPage >= totalPages}
                    onClick={() => handlePageChange(currentPage + 1)}
                    size="sm"
                    type="button"
                    variant="toolbarAction"
                  >
                    {t("pagination.nextPage")}
                  </Button>
                </div>
              </div>
            </div>
          </>
        ) : null}
      </section>
    </div>
  );
}

function ApprovalListEmptyTable({ t }: { t: ReturnType<typeof useTranslations> }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[960px] text-left text-sm">
        <thead className="border-b border-[color:var(--line)] text-xs font-extrabold text-[color:var(--muted)]">
          <tr>
            <th className="px-5 py-4">{t("table.approval")}</th>
            <th className="px-5 py-4">{t("table.status")}</th>
            <th className="px-5 py-4 text-right">{t("table.amount")}</th>
            <th className="px-5 py-4">{t("table.purpose")}</th>
            <th className="px-5 py-4">{t("table.applicant")}</th>
            <th className="px-5 py-4">{t("table.action")}</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td className="px-5 py-10 text-center" colSpan={6}>
              {/* AI 编辑注释：Approvals 空态和 Pending 一样保留真实表头，
                  让用户知道当前筛选范围已经加载完成，只是没有审批单。
                  文案放在 tbody 的居中空行里，避免空态变成表格外侧的小提示块。 */}
              <div aria-live="polite" className="mx-auto flex min-h-[360px] max-w-md flex-col items-center justify-center">
                <h2 className="text-base font-extrabold text-[color:var(--ink)]">{t("states.emptyTitle")}</h2>
                <p className="mt-2 text-sm font-semibold leading-6 text-[color:var(--muted)]">
                  {t("states.emptyDescription")}
                </p>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  );
}

function renderApprovalListSkeleton(t: ReturnType<typeof useTranslations>) {
  // AI 编辑注释：Approvals 列表首屏加载时也要保留真实表格结构。
  // skeleton 只表达“正在读取后端 read model”，不展示虚构审批数据，
  // 同时让表头、行高和分页区域先占位，避免数据回来时整页跳动。
  const skeletonRows = Array.from({ length: 5 }, (_, index) => index);

  return (
    <div aria-busy={true} aria-live="polite">
      <span className="sr-only">{t("states.loadingTitle")}</span>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[960px] text-left text-sm">
          <thead className="border-b border-[color:var(--line)] text-xs font-extrabold text-[color:var(--muted)]">
            <tr>
              <th className="px-5 py-4">{t("table.approval")}</th>
              <th className="px-5 py-4">{t("table.status")}</th>
              <th className="px-5 py-4 text-right">{t("table.amount")}</th>
              <th className="px-5 py-4">{t("table.purpose")}</th>
              <th className="px-5 py-4">{t("table.applicant")}</th>
              <th className="px-5 py-4">{t("table.action")}</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[color:var(--line)]">
            {skeletonRows.map((rowIndex) => (
              <tr key={`approval-list-skeleton-${rowIndex}`}>
                <td className="px-5 py-4 align-top">
                  <div className={`${SKELETON_BLOCK_CLASS_NAME} h-5 w-56`} />
                  <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-2 h-3 w-24`} />
                </td>
                <td className="px-5 py-4 align-top">
                  <div className={`${SKELETON_BLOCK_CLASS_NAME} h-7 w-28 rounded-full`} />
                </td>
                <td className="px-5 py-4 align-top">
                  <div className={`${SKELETON_BLOCK_CLASS_NAME} ml-auto h-5 w-24`} />
                </td>
                <td className="px-5 py-4 align-top">
                  <div className={`${SKELETON_BLOCK_CLASS_NAME} h-4 w-64 max-w-full`} />
                  <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-2 h-4 w-40 max-w-full`} />
                </td>
                <td className="px-5 py-4 align-top">
                  <div className={`${SKELETON_BLOCK_CLASS_NAME} h-4 w-40`} />
                  <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-2 h-3 w-28`} />
                </td>
                <td className="px-5 py-4 align-top">
                  <div className={`${SKELETON_BLOCK_CLASS_NAME} h-4 w-20`} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="border-t border-[color:var(--line)] bg-white/[0.96] px-5 py-4">
        <div className="flex items-center justify-between gap-3">
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-4 w-28`} />
          <div className="flex gap-2.5">
            <div className={`${SKELETON_BLOCK_CLASS_NAME} h-8 w-24`} />
            <div className={`${SKELETON_BLOCK_CLASS_NAME} h-8 w-20`} />
          </div>
        </div>
      </div>
    </div>
  );
}

function ApprovalListRow({
  approvalDetailBasePath,
  currentRole,
  item,
  locale,
  approvalT,
  t,
}: {
  approvalDetailBasePath: string;
  currentRole?: string | null;
  item: ApprovalTicketListItemContract;
  locale: string;
  approvalT: (key: string, values?: Record<string, string | number>) => string;
  t: (key: string, values?: Record<string, string | number>) => string;
}) {
  const ticket = item.ticket;
  // 当前页面可同时运行在 Web 工作台和 Teams Personal Tab。
  // 详情路径统一交给 helper 拼接，role/draft 语义不写入主键，也不会让 Teams 入口跳回 Web 入口。
  const href =
    buildApprovalDetailHref(ticket.id, currentRole, ticket.status, approvalDetailBasePath)
    ?? item.detail_href
    ?? `${approvalDetailBasePath}/${encodeURIComponent(item.ticket.id)}`;
  const typeLabel = resolveApprovalListLabel(t, `ticketTypeLabels.${ticket.ticket_type}`, {
    fallback: formatApprovalLabel(ticket.ticket_type),
  });
  const title = item.title ?? resolveApprovalListLabel(t, `titleFallbacks.${ticket.ticket_type}`, {
    fallback: resolveApprovalListLabel(t, "titleFallbacks.unknown", {
      fallback: formatApprovalLabel(ticket.ticket_type),
    }),
  });
  const applicant = item.applicant_label ?? t("emptyValue");
  const purpose = item.purpose ?? t("emptyValue");
  const terminalDecision = normalizeApprovalTerminalDecision(item.terminal_decision);
  const statusLabel = formatApprovalListStatusLabel(ticket.status, terminalDecision, approvalT);

  return (
    <tr>
      <td className="px-5 py-4 align-top">
        <p className="max-w-[320px] font-extrabold text-[color:var(--ink)]">{title}</p>
        <p className="mt-1 text-xs font-bold text-[color:var(--muted)]">{typeLabel}</p>
      </td>
      <td className="px-5 py-4 align-top">
        <Badge className="whitespace-nowrap" variant={getApprovalTone(ticket.status, terminalDecision)}>
          {statusLabel}
        </Badge>
      </td>
      <td className="px-5 py-4 text-right align-top font-extrabold tabular-nums text-[color:var(--ink)]">
        {formatApprovalCurrency(ticket.amount_minor, ticket.currency, locale)}
      </td>
      <td className="px-5 py-4 align-top">
        <p className="max-w-[360px] font-semibold leading-6 text-[color:var(--ink)]">{purpose}</p>
      </td>
      <td className="px-5 py-4 align-top">
        <p className="font-semibold text-[color:var(--ink)]">{applicant}</p>
        <p className="mt-1 text-xs font-bold text-[color:var(--muted)]">
          {formatIsoDateTime(item.updated_at, locale)}
        </p>
      </td>
      <td className="px-5 py-4 align-top">
        {/* AI 编辑注释：列表行操作采用文本链接而不是按钮，避免每行都出现重型控件。
            审批动作仍在详情页执行，列表这里只承担跳转入口。 */}
        <Link
          className="inline-flex items-center font-extrabold text-[color:var(--brand-end)] underline-offset-4 hover:underline"
          to={href}
        >
          {item.requires_action ? t("actions.handle") : t("actions.view")}
        </Link>
      </td>
    </tr>
  );
}

function normalizeApprovalTerminalDecision(value: string | null | undefined): ApprovalTerminalDecision | null {
  return value === "approved" || value === "rejected" ? value : null;
}

function formatApprovalListStatusLabel(
  status: string,
  terminalDecision: ApprovalTerminalDecision | null,
  t: (key: string, values?: Record<string, string | number>) => string,
) {
  if (status === "closed" && terminalDecision) {
    const decisionLabel =
      terminalDecision === "approved" ? t("timelineDecisionApproved") : t("reject");
    return `${decisionLabel} & ${t("timelineDecisionClosed").toLowerCase()}`;
  }
  return formatApprovalLabel(status);
}

function resolveApprovalListLabel(
  t: (key: string, values?: Record<string, string | number>) => string,
  key: string,
  { fallback }: { fallback: string },
) {
  // AI 编辑注释：审批类型来源于后端受控枚举，但历史数据可能出现旧值。
  // 动态 key 未命中时回退到格式化枚举，避免把 i18n key 直接渲染给用户。
  const label = t(key);
  return label === key || label === `approvalsList.${key}` ? fallback : label;
}

function ApprovalListStateBlock({
  description,
  isLoading = false,
  title,
}: {
  description: string;
  isLoading?: boolean;
  title: string;
}) {
  return (
    <div className="p-4" aria-busy={isLoading || undefined} aria-live="polite">
      {isLoading ? (
        <div className="mb-4 flex items-center gap-3">
          <span
            aria-hidden="true"
            className="h-5 w-5 animate-spin rounded-full border-2 border-[color:var(--brand-end)] border-t-transparent"
          />
          <span className="text-sm font-bold text-[color:var(--muted)]">{title}</span>
        </div>
      ) : null}
      <h2 className="text-base font-extrabold text-[color:var(--ink)]">{title}</h2>
      <p className="mt-2 text-sm font-semibold leading-6 text-[color:var(--muted)]">{description}</p>
    </div>
  );
}
