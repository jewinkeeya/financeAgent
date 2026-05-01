import { Link } from "react-router-dom";
import { Button } from "@keeya/ui";

import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import { formatDueDate, getWorkItemRoute, type WorkItem } from "@/lib/workspace-runtime";

import { PriorityBadge } from "./status-badge";

type WorkItemListProps = {
  items: WorkItem[];
  compact?: boolean;
};

export function WorkItemList({ compact = false, items }: WorkItemListProps) {
  // 该列表被多个 artifact 详情页复用，不能让“due / Open”等共享 UI 文案留在调用方。
  // 日期也使用当前 locale，保证嵌套列表和外层页面的国际化口径一致。
  const locale = useLocale();
  const t = useTranslations("pending");

  return (
    <div className="overflow-hidden rounded-[8px] border border-[color:var(--line)] bg-white/86">
      <div className="divide-y divide-[color:var(--line)]">
        {items.map((item) => (
          <article className="grid gap-4 p-4 lg:grid-cols-[1fr_auto] lg:items-center" key={item.id}>
            <div className="min-w-0 space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <PriorityBadge priority={item.priority} />
                <span className="text-xs font-semibold uppercase text-[color:var(--muted)]">
                  {item.requiredActionType.replaceAll("_", " ")}
                </span>
              </div>
              <div>
                <h2 className="text-base font-extrabold tracking-normal text-[color:var(--ink)]">{item.title}</h2>
                {!compact ? (
                  <p className="mt-1 text-sm font-semibold leading-6 text-[color:var(--muted)]">{item.description}</p>
                ) : null}
              </div>
              <p className="text-xs font-bold text-[color:var(--muted)]">
                {item.assignee} · {t("due")} {formatDueDate(item.dueAt, locale)} · {item.businessState.replaceAll("_", " ")}
              </p>
            </div>
            <Button asChild variant="outline">
              <Link to={getWorkItemRoute(item)}>{t("open")}</Link>
            </Button>
          </article>
        ))}
      </div>
    </div>
  );
}
