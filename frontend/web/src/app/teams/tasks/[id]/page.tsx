import { useEffect, useMemo, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { Badge, Button } from "@keeya/ui";

import { PageHeader } from "@/components/workspace/page-header";
import { useI18nFormatters, useTranslations } from "@/i18n/i18n-provider";
import { fetchTaskInboxItem } from "@/lib/tasks-api";
import {
  readTaskInboxMessageVersion,
  readTaskInboxRefType,
} from "@/lib/task-inbox-routes";
import { buildTeamsInboxDetail } from "@/lib/task-inbox-view-model";
import type { MainChatRunResult } from "@/lib/main-chat-run-result";
import type { TaskInboxItem } from "@/lib/tasks-api";

type TeamsTaskDetailLoadState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | {
      item: TaskInboxItem;
      runResultSurface?: Pick<MainChatRunResult, "actionFailureCode" | "actionState">;
      status: "ready";
    };

function getBadgeVariant(tone: "default" | "success" | "warning" | "destructive") {
  return tone;
}

export default function TeamsTaskDetailPage() {
  const { id } = useParams();
  const [searchParams] = useSearchParams();
  const formatters = useI18nFormatters();
  const t = useTranslations("teams");
  const [loadState, setLoadState] = useState<TeamsTaskDetailLoadState>({ status: "loading" });
  const searchParamText = searchParams.toString();

  useEffect(() => {
    let isMounted = true;
    const requestSearchParams = new URLSearchParams(searchParamText);

    // 详情页保留旧 Teams 卡片入口的 item id，但状态判断仍交给
    // `/tasks/inbox/{item_id}`；后端会把 stale/superseded action round 转成
    // open_latest/readonly，前端只按返回的 action_state 选择展示。
    async function loadTask() {
      if (!id) {
        setLoadState({ status: "error", message: "" });
        return;
      }
      try {
        // 中文注释：Teams 详情页现在同时兼容标准的 notification/item 入口，
        // 以及由旧 `/tasks/{job_id}` 链接规范化后带来的 `ref_type=job` 查询参数。
        const item = await fetchTaskInboxItem(id, {
          messageVersion: readTaskInboxMessageVersion(requestSearchParams),
          refType: readTaskInboxRefType(requestSearchParams.get("ref_type")),
          surface: "teams",
        });
        if (isMounted) {
          setLoadState({ status: "ready", item });
        }
      } catch (error) {
        if (isMounted) {
          setLoadState({
            status: "error",
            message: error instanceof Error ? error.message : "",
          });
        }
      }
    }

    void loadTask();
    return () => {
      isMounted = false;
    };
  }, [id, searchParamText]);

  const detail = useMemo(
    () =>
      loadState.status === "ready"
        ? buildTeamsInboxDetail(loadState.item, (value) => formatters.dueDate(value))
        : null,
    [formatters, loadState],
  );
  const detailTitle = detail?.title ?? t("taskDetail");

  return (
    <div className="space-y-4 px-5 py-4">
      <PageHeader
        action={
          <Button asChild variant="outline">
            <Link to="/teams/tasks">{t("backToTasks")}</Link>
          </Button>
        }
        description={t("description")}
        eyebrow={t("personalTab")}
        title={detailTitle}
      />

      <section className="rounded-[8px] border border-white/90 bg-white/[0.92] p-4 shadow-[var(--shadow-card)]">
        {loadState.status === "loading" ? (
          <TaskDetailStateBlock description={t("loadingDescription")} title={t("loadingTitle")} />
        ) : null}
        {loadState.status === "error" ? (
          <TaskDetailStateBlock description={`${t("errorDescription")} ${loadState.message}`.trim()} title={t("errorTitle")} />
        ) : null}
        {detail ? (
          <>
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div>
                <p className="text-sm font-extrabold text-[color:var(--muted)]">{t("taskDetail")}</p>
                <h2 className="mt-3 text-3xl font-extrabold leading-tight text-[color:var(--ink)]">
                  {detailTitle}
                </h2>
                <p className="mt-3 max-w-2xl text-sm font-bold leading-6 text-[color:var(--muted)]">
                  {t(detail.guidanceKey)}
                </p>
              </div>
              <Badge variant={getBadgeVariant(detail.badgeTone)}>{t(detail.statusKey)}</Badge>
            </div>

            <div className="mt-4 rounded-[8px] border border-[#dce3ff] bg-[#f7f9ff] p-5">
              <p className="text-sm font-extrabold text-[color:var(--ink)]">{t("whatHappensNext")}</p>
              <p className="mt-2 text-sm font-bold leading-6 text-[color:var(--muted)]">{t(detail.guidanceKey)}</p>
            </div>

            <div className="mt-4 grid gap-3 sm:grid-cols-2">
              {detail.detailRows.map(({ labelKey, value }) => (
                <div className="rounded-[8px] bg-[#f7f9ff] p-5" key={labelKey}>
                  <p className="text-sm font-extrabold text-[color:var(--ink)]">{t(labelKey)}</p>
                  <p className="mt-2 text-sm font-bold leading-6 text-[color:var(--muted)]">{value}</p>
                </div>
              ))}
            </div>

            <div className="mt-4 flex flex-wrap gap-3">
              <Button asChild>
                <Link to={detail.href}>{t(detail.actionLabelKey)}</Link>
              </Button>
              <Button asChild variant="outline">
                <Link to="/teams/tasks">{t("backToTasks")}</Link>
              </Button>
            </div>
          </>
        ) : null}
      </section>
    </div>
  );
}

function TaskDetailStateBlock({ description, title }: { description: string; title: string }) {
  return (
    <div aria-live="polite">
      <p className="text-base font-extrabold text-[color:var(--ink)]">{title}</p>
      <p className="mt-2 text-sm font-bold leading-6 text-[color:var(--muted)]">{description}</p>
    </div>
  );
}
