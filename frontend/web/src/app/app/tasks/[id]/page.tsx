import { useEffect, useMemo, useState } from "react";
import { Link, useLocation, useParams, useSearchParams } from "react-router-dom";
import { Badge, Button } from "@keeya/ui";

import { useAuth } from "@/auth/auth-provider";
import { PageHeader } from "@/components/workspace/page-header";
import { useWorkspaceAssistantArtifactContext } from "@/components/workspace/workspace-assistant-artifact-context";
import { useI18nFormatters, useLocale, useTranslations } from "@/i18n/i18n-provider";
import { ApiError } from "@/lib/api-client";
import { confirmTaskInboxOcrCandidate, fetchTaskInboxItem } from "@/lib/tasks-api";
import {
  readTaskInboxMessageVersion,
  readTaskInboxRefType,
} from "@/lib/task-inbox-routes";
import { dispatchTaskInboxRefresh } from "@/lib/task-inbox-summary";
import { buildDesktopInboxDetail } from "@/lib/task-inbox-view-model";
import type { TaskInboxItem } from "@/lib/tasks-api";
import { buildTaskWorkspaceArtifactContext } from "@/lib/workspace-assistant-context";
import { NotFoundPage } from "@/pages/not-found-page";

type DesktopTaskDetailLoadState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ready"; item: TaskInboxItem };

type OcrConfirmState =
  | { status: "idle" }
  | { status: "submitting" }
  | { status: "accepted"; message: string }
  | { status: "error"; message: string };

function getBadgeVariant(tone: "default" | "success" | "warning" | "destructive") {
  return tone;
}

export default function DesktopTaskDetailPage() {
  const { id } = useParams();
  const [searchParams] = useSearchParams();
  const location = useLocation();
  const { authContext } = useAuth();
  const formatters = useI18nFormatters();
  const locale = useLocale();
  const pendingT = useTranslations("pending");
  const t = useTranslations("taskDetail");
  const [loadState, setLoadState] = useState<DesktopTaskDetailLoadState>({ status: "loading" });
  const [notFound, setNotFound] = useState(false);
  const [confirmState, setConfirmState] = useState<OcrConfirmState>({ status: "idle" });
  const [reloadNonce, setReloadNonce] = useState(0);
  const searchParamText = searchParams.toString();
  const assistantArtifactContext = useMemo(
    () =>
      loadState.status === "ready"
        ? buildTaskWorkspaceArtifactContext({
            item: loadState.item,
          })
        : null,
    [loadState],
  );

  // AI 编辑注释：任务详情页把当前 Inbox item 的阻塞原因、job/work item 状态和业务引用发给右侧助手。
  // action_token 和 deeplink 仍只用于正式接口/路由，不进入 LLM 上下文。
  useWorkspaceAssistantArtifactContext(assistantArtifactContext);

  useEffect(() => {
    let isMounted = true;
    const requestSearchParams = new URLSearchParams(searchParamText);

    async function loadTask() {
      if (!id) {
        setLoadState({ status: "error", message: "" });
        return;
      }

      try {
        // 中文注释：桌面详情页兼容两类入口：
        // 1. 新的 `/app/tasks/:id` 详情页；
        // 2. 旧 deeplink 重写后带来的 `ref_type=job`/`message_version` 查询参数。
        // 详情接口本身负责在当前租户内解析 notification/job/work_item，前端只负责把
        // URL 里的显式引用信息原样传回去，不自己猜测任务归属。
        const item = await fetchTaskInboxItem(id, {
          messageVersion: readTaskInboxMessageVersion(requestSearchParams),
          refType: readTaskInboxRefType(requestSearchParams.get("ref_type")),
          surface: "desktop",
        });
        if (isMounted) {
          setLoadState({ status: "ready", item });
          setNotFound(false);
        }
      } catch (error) {
        if (!isMounted) {
          return;
        }
        if (error instanceof ApiError && error.status === 404) {
          setNotFound(true);
          return;
        }
        setLoadState({
          status: "error",
          message: error instanceof Error ? error.message : "",
        });
      }
    }

    void loadTask();
    return () => {
      isMounted = false;
    };
  }, [id, reloadNonce, searchParamText]);

  const detail = useMemo(
    () =>
      loadState.status === "ready"
        ? buildDesktopInboxDetail(loadState.item, (value) => formatters.dueDate(value))
        : null,
    [formatters, loadState],
  );

  const currentRoute = `${location.pathname}${location.search}`;
  const showPrimaryAction = Boolean(detail && !detail.ocrCandidate && detail.href !== currentRoute);
  const showOcrConfirmAction = Boolean(
    detail?.ocrCandidate &&
      loadState.status === "ready" &&
      loadState.item.action_state === "actionable" &&
      loadState.item.action_token &&
      authContext,
  );
  const detailTitle = detail?.titleKey ? t(detail.titleKey) : detail?.title;

  async function handleConfirmOcrCandidate() {
    if (loadState.status !== "ready" || !authContext) {
      return;
    }
    setConfirmState({ status: "submitting" });
    try {
      const response = await confirmTaskInboxOcrCandidate({
        authContext,
        item: loadState.item,
        locale,
      });
      setConfirmState({ status: "accepted", message: response.message });
      // AI 编辑注释：任务详情完成动作后，侧栏 Pending 红点和列表都要回到同一份
      // 最新 inbox；这里复用共享 refresh helper，避免各页面继续手写事件名。
      dispatchTaskInboxRefresh();
      setReloadNonce((value) => value + 1);
    } catch (error) {
      setConfirmState({
        status: "error",
        message: error instanceof Error ? error.message : t("ocrCandidate.confirmError"),
      });
    }
  }

  if (notFound) {
    return <NotFoundPage />;
  }

  return (
    <div className="space-y-4">
      <PageHeader
        action={
          <Button asChild variant="outline">
            <Link to="/app/pending">{t("backToPending")}</Link>
          </Button>
        }
        description={t("description")}
        eyebrow={t("eyebrow")}
        title={detailTitle ?? t("title")}
      />

      <section className="rounded-[8px] border border-white/90 bg-white/[0.92] p-4 shadow-[var(--shadow-card)]">
        {loadState.status === "loading" ? (
          <TaskDetailStateBlock description={t("loadingDescription")} title={t("loadingTitle")} />
        ) : null}
        {loadState.status === "error" ? (
          <TaskDetailStateBlock
            description={`${t("errorDescription")} ${loadState.message}`.trim()}
            title={t("errorTitle")}
          />
        ) : null}
        {detail ? (
          <>
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div>
                <p className="text-sm font-extrabold text-[color:var(--muted)]">{t("title")}</p>
                <h2 className="mt-3 text-3xl font-extrabold leading-tight text-[color:var(--ink)]">
                  {detailTitle}
                </h2>
                <p className="mt-3 max-w-3xl text-sm font-bold leading-6 text-[color:var(--muted)]">
                  {t(detail.guidanceKey)}
                </p>
              </div>
              <Badge variant={getBadgeVariant(detail.badgeTone)}>{pendingT(detail.statusKey)}</Badge>
            </div>

            <div className="mt-4 rounded-[8px] border border-[#dce3ff] bg-[#f7f9ff] p-5">
              <p className="text-sm font-extrabold text-[color:var(--ink)]">{t("whatHappensNext")}</p>
              <p className="mt-2 text-sm font-bold leading-6 text-[color:var(--muted)]">
                {t(detail.guidanceKey)}
              </p>
            </div>

            <div className="mt-4 grid gap-3 sm:grid-cols-2">
              {detail.detailRows.map(({ labelKey, value }) => (
                <div className="rounded-[8px] bg-[#f7f9ff] p-5" key={labelKey}>
                  <p className="text-sm font-extrabold text-[color:var(--ink)]">{t(labelKey)}</p>
                  <p className="mt-2 text-sm font-bold leading-6 text-[color:var(--muted)]">{value}</p>
                </div>
              ))}
            </div>

            {detail.ocrCandidate ? (
              <section className="mt-4 rounded-[8px] border border-[#dce3ff] bg-white p-5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <p className="text-sm font-extrabold text-[color:var(--ink)]">
                      {t(detail.ocrCandidate.sectionTitleKey)}
                    </p>
                    <p className="mt-2 text-sm font-bold leading-6 text-[color:var(--muted)]">
                      {t(detail.ocrCandidate.hintKey)}
                    </p>
                  </div>
                  <Badge variant="warning">{t(detail.ocrCandidate.confirmationStatusKey)}</Badge>
                </div>
                <div className="mt-4 flex flex-wrap gap-2">
                  <Badge>{t(detail.ocrCandidate.sourceKey)}</Badge>
                  {detail.ocrCandidate.reasonBadges.map((reason) => (
                    <Badge key={reason.code} title={reason.code} variant="warning">
                      {t(reason.labelKey)}
                    </Badge>
                  ))}
                </div>
                <div className="mt-5 grid gap-3 md:grid-cols-2">
                  {detail.ocrCandidate.fields.map((field) => (
                    <div className="rounded-[8px] bg-[#f7f9ff] p-4" key={field.key}>
                      <div className="flex items-center justify-between gap-3">
                        <p className="text-sm font-extrabold text-[color:var(--ink)]">{field.label}</p>
                        <span className="text-xs font-extrabold uppercase tracking-[0.16em] text-[color:var(--muted)]">
                          {t(field.statusKey)}
                        </span>
                      </div>
                      <p className="mt-2 break-words text-sm font-bold leading-6 text-[color:var(--muted)]">
                        {field.value || t("ocrCandidate.emptyValue")}
                      </p>
                    </div>
                  ))}
                </div>
              </section>
            ) : null}

            {confirmState.status === "accepted" ? (
              <p className="mt-4 text-sm font-bold text-emerald-700">
                {t("ocrCandidate.confirmAccepted")}
              </p>
            ) : null}
            {confirmState.status === "error" ? (
              <p className="mt-4 text-sm font-bold text-rose-700">
                {`${t("ocrCandidate.confirmError")} ${confirmState.message}`.trim()}
              </p>
            ) : null}

            <div className="mt-4 flex flex-wrap gap-3">
              {showOcrConfirmAction ? (
                <Button
                  disabled={confirmState.status === "submitting"}
                  onClick={() => {
                    void handleConfirmOcrCandidate();
                  }}
                  type="button"
                >
                  {confirmState.status === "submitting"
                    ? t("ocrCandidate.confirming")
                    : pendingT(detail.actionLabelKey)}
                </Button>
              ) : null}
              {showPrimaryAction ? (
                <Button asChild>
                  <Link to={detail.href}>{pendingT(detail.actionLabelKey)}</Link>
                </Button>
              ) : null}
              <Button asChild variant="outline">
                <Link to="/app/pending">{t("backToPending")}</Link>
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
