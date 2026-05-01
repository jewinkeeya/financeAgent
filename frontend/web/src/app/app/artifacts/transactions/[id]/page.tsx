"use client";

import { Link, useParams } from "react-router-dom";
import { useEffect, useMemo, useState } from "react";
import { Button } from "@keeya/ui";
import type { PcgCategoryListItemContract } from "@keeya/contracts";

import { useAuth } from "@/auth/auth-provider";
import { useWorkspaceAssistantArtifactContext } from "@/components/workspace/workspace-assistant-artifact-context";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import { NotFoundPage } from "@/pages/not-found-page";
import { ApiError } from "@/lib/api-client";
import {
  fetchPcgCategories,
  fetchTransactionDetail,
  saveTransactionClassification,
  type TransactionDetailSnapshot,
} from "@/lib/transactions-api";
import {
  buildCategoryLookup,
  buildTransactionManualActionItems,
  buildTransactionDetailFacts,
  buildTransactionLinkedEvidenceCards,
  formatTransactionAmount,
  formatTransactionDate,
  formatTransactionStatusLabel,
  getTransactionPrimaryStatusMeta,
  isTransactionManualReconciliationAvailable,
} from "@/lib/transactions-display";
import { buildTransactionWorkspaceArtifactContext } from "@/lib/workspace-assistant-context";
import { ManualReconciliationDrawer } from "./manual-reconciliation-drawer";

const DETAIL_SECTION_TITLE_CLASS_NAME = "text-[16px] font-extrabold tracking-normal text-[color:var(--ink)]";
const DETAIL_SECTION_DESCRIPTION_CLASS_NAME = "text-[14px] font-semibold leading-6 text-[color:var(--muted)]";
const DETAIL_FIELD_LABEL_CLASS_NAME = "text-[13px] font-semibold leading-5 text-[color:var(--muted)]";
const DETAIL_FIELD_VALUE_CLASS_NAME = "min-w-0 break-words text-[14px] font-semibold leading-5 text-[color:var(--ink)]";
const DETAIL_PAGE_STACK_CLASS_NAME = "grid gap-4";
const STATEMENT_FACT_LIST_CLASS_NAME = "mt-4 grid gap-x-8 gap-y-3 sm:grid-cols-2";
const STATEMENT_FACT_ROW_CLASS_NAME =
  "grid min-w-0 gap-1 sm:grid-cols-[136px_minmax(0,1fr)] sm:items-baseline";
const LINKED_EVIDENCE_LIST_CLASS_NAME = "mt-4 grid gap-3";
const LINKED_EVIDENCE_CARD_CLASS_NAME =
  "rounded-[8px] border border-[color:var(--line)] bg-[linear-gradient(180deg,rgba(255,255,255,0.92)_0%,rgba(239,245,255,0.95)_100%)] px-4 py-4 shadow-[var(--shadow-soft)]";
const LINKED_EVIDENCE_EMPTY_CLASS_NAME =
  "mt-4 rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/45 px-4 py-4";
const SKELETON_BLOCK_CLASS_NAME = "animate-pulse rounded-[8px] bg-[color:var(--surface)]";
const DETAIL_NATIVE_FIELD_CLASS_NAME =
  "mt-2 min-h-11 w-full rounded-control border border-[color:var(--line)] bg-white px-3 text-[14px] font-semibold text-[color:var(--ink)] outline-none transition focus:border-[color:var(--accent)] focus:ring-2 focus:ring-[color:var(--accent)]/20 disabled:cursor-not-allowed disabled:opacity-60";

type ClassificationDraft = {
  applyToFuture: boolean;
  pcgCode: string;
  reasoning: string;
};

export default function TransactionDetailPage() {
  const { id } = useParams();
  const { authContext, status: authStatus } = useAuth();
  const locale = useLocale();
  const t = useTranslations("artifacts.transactions");
  const tRules = useTranslations("settings.rulesDrawer");

  const [snapshot, setSnapshot] = useState<TransactionDetailSnapshot | null>(null);
  const [pcgCatalog, setPcgCatalog] = useState<PcgCategoryListItemContract[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [isClassificationSaving, setIsClassificationSaving] = useState(false);
  const [manualDrawerOpen, setManualDrawerOpen] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const [classificationDraft, setClassificationDraft] = useState<ClassificationDraft>({
    applyToFuture: false,
    pcgCode: "",
    reasoning: "",
  });
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [manualReconciliationMessage, setManualReconciliationMessage] = useState<string | null>(null);
  const assistantArtifactContext = useMemo(
    () =>
      snapshot
        ? buildTransactionWorkspaceArtifactContext({
            locale,
            snapshot,
          })
        : null,
    [locale, snapshot],
  );

  // AI 编辑注释：流水详情页把当前银行流水、分类状态和关联对象摘要发布给 workspace shell，
  // 右侧助手才能在用户追问“为什么没分类/为什么没匹配”时使用当前页上下文，而不是只看聊天文本。
  useWorkspaceAssistantArtifactContext(assistantArtifactContext);

  useEffect(() => {
    if (!id) {
      setNotFound(true);
      return;
    }
    const transactionId = id;
    let active = true;

    async function loadDetail() {
      // AI 编辑注释：交易详情现在承担“人工分类 + 人工对账”的正式工作台职责，
      // 因此必须同时读取 transaction detail 真相和 PCG 目录真相。
      // 这里保持两份数据都来自后端接口，前端只维护临时表单草稿，不自行派生分类目录、
      // 匹配候选或可写权限。
      setIsLoading(true);

      try {
        const [nextSnapshot, nextCatalog] = await Promise.all([
          fetchTransactionDetail(transactionId),
          fetchPcgCategories(locale),
        ]);
        if (!active) {
          return;
        }
        setSnapshot(nextSnapshot);
        setPcgCatalog(nextCatalog.items.filter((item) => item.allow_manual_classification));
        setError(null);
        setNotFound(false);
      } catch (loadError) {
        if (!active) {
          return;
        }
        if (loadError instanceof ApiError && loadError.status === 404) {
          setNotFound(true);
        } else {
          setError(getErrorMessage(loadError, t("emptyList")));
        }
      } finally {
        if (active) {
          setIsLoading(false);
        }
      }
    }

    void loadDetail();

    return () => {
      active = false;
    };
  }, [id, locale, refreshKey, t]);

  useEffect(() => {
    if (!snapshot) {
      return;
    }
    // AI 编辑注释：详情页里的分类草稿永远从最新 detail payload 重置，
    // 这样手工修正成功、权限变化或后端自动重跑后，页面会回到正式分类真相，
    // 不会继续残留浏览器里已经过期的旧选择。
    setClassificationDraft({
      applyToFuture: false,
      pcgCode: snapshot.transaction.pcg_code ?? "",
      reasoning: snapshot.transaction.reasoning ?? "",
    });
  }, [snapshot]);

  if (notFound) {
    return <NotFoundPage />;
  }

  if (isLoading && !snapshot) {
    return (
      <div aria-busy="true" className="space-y-4">
        <div className="px-1">
          <Link
            className="inline-flex items-center gap-3 text-base font-bold text-[color:var(--muted)] transition hover:text-[color:var(--accent)]"
            to="/app/artifacts/transactions"
          >
            <span aria-hidden="true" className="text-xl leading-none">
              ←
            </span>
            <span>{t("backToTransactions")}</span>
          </Link>
        </div>
        {renderTransactionDetailSkeleton()}
      </div>
    );
  }

  if (!snapshot) {
    return (
      <div className="space-y-4">
        <div className="px-1">
          <Link
            className="inline-flex items-center gap-3 text-base font-bold text-[color:var(--muted)] transition hover:text-[color:var(--accent)]"
            to="/app/artifacts/transactions"
          >
            <span aria-hidden="true" className="text-xl leading-none">
              ←
            </span>
            <span>{t("backToTransactions")}</span>
          </Link>
        </div>
        <section className="rounded-[8px] border border-rose-200 bg-rose-50/70 p-4 shadow-[var(--shadow-card)]">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <p className="text-sm font-bold text-rose-700">{error ?? t("emptyList")}</p>
            <Button
              onClick={() => {
                window.location.reload();
              }}
              size="sm"
              type="button"
              variant="outline"
            >
              {t("common.retry")}
            </Button>
          </div>
        </section>
      </div>
    );
  }

  const detailFacts = buildTransactionDetailFacts(snapshot, locale, t);
  const linkedEvidenceCards = buildTransactionLinkedEvidenceCards(snapshot, locale, t);
  const transactionId = snapshot.transaction.id;
  const detailTitle = snapshot.transaction.bank_reference ?? snapshot.transaction.id;
  const primaryStatus = getTransactionPrimaryStatusMeta(snapshot.transaction);
  const categoryLookup = buildCategoryLookup(pcgCatalog);
  const classificationOptions = pcgCatalog.map((item) => ({ code: item.pcg_code, label: item.label }));
  const manualActionItems = buildTransactionManualActionItems(snapshot.transaction);
  const currentCategoryLabel = snapshot.transaction.pcg_code
    ? (categoryLookup.get(snapshot.transaction.pcg_code)?.label ?? snapshot.transaction.pcg_code)
    : t("categoryUncategorized");
  const currentClassificationStatus = formatTransactionStatusLabel(snapshot.transaction.classification_status);
  const currentClassificationSource = formatTransactionStatusLabel(snapshot.transaction.source);
  const currentClassificationConfidence = formatConfidence(snapshot.transaction.confidence);
  const hasClassificationWritePermission =
    authStatus === "authenticated"
    && Boolean(authContext?.permissions.allowed_actions.includes("classification.reclassify"));
  const classificationChanged =
    classificationDraft.pcgCode !== (snapshot.transaction.pcg_code ?? "")
    || classificationDraft.reasoning.trim() !== (snapshot.transaction.reasoning ?? "").trim()
    || classificationDraft.applyToFuture;
  const canSaveClassification =
    hasClassificationWritePermission
    && classificationDraft.pcgCode.trim().length > 0
    && classificationChanged
    && !isClassificationSaving;
  const canStartManualReconciliation = isTransactionManualReconciliationAvailable(snapshot.transaction);
  const hasReconciliationRunPermission =
    authStatus === "authenticated"
    && Boolean(authContext)
    && authContext?.permissions.allowed_actions.includes("reconciliation.run");
  const canOpenManualReconciliation =
    canStartManualReconciliation && hasReconciliationRunPermission;

  async function handleClassificationSave() {
    if (!canSaveClassification) {
      return;
    }

    setIsClassificationSaving(true);
    setManualReconciliationMessage(null);
    setError(null);

    try {
      await saveTransactionClassification(transactionId, {
        apply_to_future: classificationDraft.applyToFuture,
        pcg_code: classificationDraft.pcgCode,
        reasoning: classificationDraft.reasoning.trim() ? classificationDraft.reasoning.trim() : null,
      });
      // AI 编辑注释：人工分类成功后只刷新 detail API，
      // 不在浏览器本地把状态改成“已定稿”，避免漏掉后端回写的 source/confidence/version
      // 和可能触发的后续报表刷新引用。
      setRefreshKey((value) => value + 1);
    } catch (saveError) {
      setError(getErrorMessage(saveError, t("emptyList")));
    } finally {
      setIsClassificationSaving(false);
    }
  }

  function handleManualReconciliationSaved() {
    // AI 编辑注释：抽屉保存成功后只触发详情 API 重新读取，
    // 页面不在本地推导“已匹配/部分匹配”结论，避免绕过后端 allocation truth。
    setManualDrawerOpen(false);
    setManualReconciliationMessage(t("manualReconciliationSaved"));
    setError(null);
    setRefreshKey((value) => value + 1);
  }

  return (
    <div className="space-y-4">
      {/* AI 编辑注释：详情页按“流水对象头部 -> 流水事实 -> 关联审批与证据”的纵向证据流组织。
          关联模块解释这条流水对应哪件业务事由，不再作为桌面端侧边 inspector 与流水事实并列。 */}
      <section className={DETAIL_PAGE_STACK_CLASS_NAME}>
        <div className="space-y-3 px-1">
          <Link
            className="inline-flex items-center gap-3 text-base font-bold text-[color:var(--muted)] transition hover:text-[color:var(--accent)]"
            to="/app/artifacts/transactions"
          >
            <span aria-hidden="true" className="text-xl leading-none">
              ←
            </span>
            <span>{t("backToTransactions")}</span>
          </Link>

          {/* AI 编辑注释：顶部标题区只展示流水对象编号、入账摘要和对账主状态；
              凭证与审批引用留在下方关联模块，避免用户把分类、清账和银行事实混成同一结论。 */}
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-3">
              <h1 className="min-w-0 flex-1 break-all text-[20px] font-extrabold tracking-normal text-[color:var(--ink)]">
                {detailTitle}
              </h1>
              <span className={getTransactionStatusBadgeClassName(primaryStatus.statusVariant)}>
                {primaryStatus.statusLabel}
              </span>
            </div>
            <p className="text-[13px] font-semibold text-[color:var(--muted)]">
              {t("reviewImportedDetail", {
                amount: formatTransactionAmount(snapshot.transaction.amount_minor, snapshot.transaction.currency, locale),
                date: formatTransactionDate(snapshot.transaction.booked_at, locale),
              })}
            </p>
          </div>
        </div>

        {error ? (
          <section className="rounded-[8px] border border-rose-200 bg-rose-50/70 p-4 shadow-[var(--shadow-card)]">
            <p className="text-sm font-bold text-rose-700">{error}</p>
          </section>
        ) : null}

        {manualActionItems.length > 0 ? (
          <section className="rounded-[8px] border border-[rgba(255,177,71,0.45)] bg-[rgba(255,248,237,0.86)] px-4 py-3 shadow-[var(--shadow-soft)]">
            {/* AI 编辑注释：这里把三类人工待办作为 detail API 的状态摘要展示，
                页面只把用户引导到下方正式表单/抽屉，不在摘要里直接改变任何分类或分摊结果。 */}
            <div className="flex flex-wrap gap-2">
              {manualActionItems.map((item) => (
                <span
                  className="inline-flex min-h-7 items-center rounded-pill border border-[rgba(255,177,71,0.55)] bg-white/70 px-3 text-[12px] font-semibold text-[color:var(--warning-foreground)]"
                  key={item.key}
                >
                  {getManualActionLabel(item.key, t)} · {item.statusLabel}
                </span>
              ))}
            </div>
          </section>
        ) : null}

        <div className="space-y-5">
          <section className="rounded-[8px] border border-white/90 bg-white/[0.94] p-4 shadow-[var(--shadow-card)]">
            <div className="space-y-2">
              <h3 className={DETAIL_SECTION_TITLE_CLASS_NAME}>{t("transactionFacts")}</h3>
              <p className={`${DETAIL_SECTION_DESCRIPTION_CLASS_NAME} max-w-2xl`}>
                {t("transactionFactsDescription")}
              </p>
            </div>
            <dl className={STATEMENT_FACT_LIST_CLASS_NAME}>
              {/* AI 编辑注释：Statement information 是流水对象的基础字段索引，
                  使用紧凑的 label/value 行列展示即可；不再把每个字段做成独立小卡片，
                  避免金额、日期、描述等事实之间被过大的留白切断。 */}
              {detailFacts.map((fact) => (
                <div
                  className={`${STATEMENT_FACT_ROW_CLASS_NAME} ${fact.span === "full" ? "sm:col-span-2" : ""}`}
                  key={fact.key}
                >
                  <dt className={DETAIL_FIELD_LABEL_CLASS_NAME}>{fact.label}</dt>
                  <dd className={DETAIL_FIELD_VALUE_CLASS_NAME}>{fact.value}</dd>
                </div>
              ))}
            </dl>
          </section>

          <section className="rounded-[8px] border border-white/90 bg-white/[0.94] p-4 shadow-[var(--shadow-card)]">
            <div className="space-y-2">
              <h3 className={DETAIL_SECTION_TITLE_CLASS_NAME}>{t("classificationDetail")}</h3>
              <p className={`${DETAIL_SECTION_DESCRIPTION_CLASS_NAME} max-w-2xl`}>
                {t("detailAmountSummary", {
                  reconciliation: primaryStatus.statusLabel,
                  source: currentClassificationSource,
                })}
              </p>
            </div>

            {/* AI 编辑注释：分类工作区一列展示“当前正式真相”，一列展示“本次拟提交草稿”。
                这样财务能同时看见后端已落库结果和正在编辑的内容，不需要离开详情页再回列表对照。 */}
            <div className="mt-4 grid gap-4 lg:grid-cols-[minmax(0,224px)_minmax(0,1fr)]">
              <div className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/45 px-4 py-4">
                <dl className="grid gap-3">
                  <div className="grid gap-1">
                    <dt className={DETAIL_FIELD_LABEL_CLASS_NAME}>{t("columnCategory")}</dt>
                    <dd className={DETAIL_FIELD_VALUE_CLASS_NAME}>{currentCategoryLabel}</dd>
                  </div>
                  <div className="grid gap-1">
                    <dt className={DETAIL_FIELD_LABEL_CLASS_NAME}>{t("columnStatus")}</dt>
                    <dd className={DETAIL_FIELD_VALUE_CLASS_NAME}>{currentClassificationStatus}</dd>
                  </div>
                  <div className="grid gap-1">
                    <dt className={DETAIL_FIELD_LABEL_CLASS_NAME}>{t("source")}</dt>
                    <dd className={DETAIL_FIELD_VALUE_CLASS_NAME}>{currentClassificationSource}</dd>
                  </div>
                  <div className="grid gap-1">
                    <dt className={DETAIL_FIELD_LABEL_CLASS_NAME}>{t("confidence", { value: "" }).trim()}</dt>
                    <dd className={DETAIL_FIELD_VALUE_CLASS_NAME}>{currentClassificationConfidence}</dd>
                  </div>
                </dl>
              </div>

              <div className="grid gap-4">
                <label className="grid gap-1.5">
                  <span className={DETAIL_FIELD_LABEL_CLASS_NAME}>{t("columnCategory")}</span>
                  <select
                    className={DETAIL_NATIVE_FIELD_CLASS_NAME}
                    disabled={!hasClassificationWritePermission}
                    onChange={(event) =>
                      setClassificationDraft((currentDraft) => ({
                        ...currentDraft,
                        pcgCode: event.target.value,
                      }))}
                    value={classificationDraft.pcgCode}
                  >
                    <option value="">{t("categoryUncategorized")}</option>
                    {classificationOptions.map((item) => (
                      <option key={item.code} value={item.code}>
                        {item.label}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="grid gap-1.5">
                  <span className={DETAIL_FIELD_LABEL_CLASS_NAME}>{t("classificationNote")}</span>
                  <textarea
                    className={`${DETAIL_NATIVE_FIELD_CLASS_NAME} min-h-[136px] resize-y py-3`}
                    disabled={!hasClassificationWritePermission}
                    onChange={(event) =>
                      setClassificationDraft((currentDraft) => ({
                        ...currentDraft,
                        reasoning: event.target.value,
                      }))}
                    value={classificationDraft.reasoning}
                  />
                </label>

                <div className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/45 px-4 py-4">
                  {/* AI 编辑注释：`apply_to_future` 只是告诉后端是否顺带沉淀 memory rule，
                      前端只表达这个布尔意图，不擅自推断未来哪些历史记录会被重分类。 */}
                  <label className="flex items-start gap-3">
                    <input
                      checked={classificationDraft.applyToFuture}
                      className="mt-1 h-4 w-4 rounded border-[color:var(--line)] text-[color:var(--accent)]"
                      disabled={!hasClassificationWritePermission}
                      onChange={(event) =>
                        setClassificationDraft((currentDraft) => ({
                          ...currentDraft,
                          applyToFuture: event.target.checked,
                        }))}
                      type="checkbox"
                    />
                    <span className="grid gap-1">
                      <span className="text-[14px] font-semibold text-[color:var(--ink)]">
                        {tRules("applyToFuture")}
                      </span>
                    </span>
                  </label>
                </div>

                <div className="flex justify-end">
                  <Button
                    className="min-h-8 px-4 text-[13px]"
                    disabled={!canSaveClassification}
                    onClick={() => {
                      void handleClassificationSave();
                    }}
                    size="sm"
                    type="button"
                  >
                    {t("reclassify")}
                  </Button>
                </div>
              </div>
            </div>
          </section>
        </div>

        <section className="space-y-4 px-1">
          <div className="flex flex-col gap-3 px-0 sm:flex-row sm:items-start sm:justify-between">
            <div className="space-y-2">
              <h3 className={DETAIL_SECTION_TITLE_CLASS_NAME}>{t("reconciliation")}</h3>
              <p className={DETAIL_SECTION_DESCRIPTION_CLASS_NAME}>
                {t("reconciliationDescription")}
              </p>
            </div>
            {canStartManualReconciliation ? (
              <Button
                className="min-h-8 shrink-0 px-4 text-[13px]"
                disabled={!canOpenManualReconciliation}
                onClick={() => setManualDrawerOpen(true)}
                size="sm"
                type="button"
                variant="outline"
              >
                {t("manualReconciliationAction")}
              </Button>
            ) : null}
          </div>
          {manualReconciliationMessage ? (
            <p className="rounded-[8px] border border-[rgba(55,198,121,0.5)] bg-[rgba(236,252,243,0.92)] px-4 py-3 text-[13px] font-semibold leading-5 text-[color:var(--success-foreground)]">
              {manualReconciliationMessage}
            </p>
          ) : null}

          {linkedEvidenceCards.length > 0 ? (
            <div className={LINKED_EVIDENCE_LIST_CLASS_NAME}>
              {/* AI 编辑注释：关联审批/凭证证据按可回看的业务对象卡片展示。
                  左侧是对象类型，中间是票据或审批摘要，右侧只保留查看入口；
                  置信度、候选数和来源等诊断信号不在流水详情主视图展开。 */}
              {linkedEvidenceCards.map((card) => (
                <article className={LINKED_EVIDENCE_CARD_CLASS_NAME} key={card.key}>
                  <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
                    <div className="flex min-w-0 items-start gap-4">
                      <span
                        aria-hidden="true"
                        className="flex h-14 w-14 shrink-0 items-center justify-center rounded-[8px] bg-[color:var(--ink)] text-[12px] font-black tracking-normal text-white shadow-[var(--shadow-soft)]"
                      >
                        {card.badgeLabel}
                      </span>

                      <div className="min-w-0 space-y-1.5">
                        <p className="text-[12px] font-extrabold leading-4 text-[color:var(--muted)]">
                          {card.kindLabel}
                        </p>
                        <h4 className="break-words text-[16px] font-extrabold tracking-normal text-[color:var(--ink)]">
                          {card.title}
                        </h4>
                        <p className="text-[13px] font-semibold leading-5 text-[color:var(--muted)]">
                          {card.primaryLine}
                        </p>
                        <p className="text-[13px] font-semibold leading-5 text-[color:var(--muted)]">
                          {card.metaLine}
                        </p>
                      </div>
                    </div>

                    <div className="flex shrink-0 justify-end">
                      <Button asChild className="min-h-8 px-4 text-[13px]" size="sm" variant="outline">
                        <Link to={card.href}>{t("viewEvidence")}</Link>
                      </Button>
                    </div>
                  </div>
                </article>
              ))}
            </div>
          ) : (
            <div className={LINKED_EVIDENCE_EMPTY_CLASS_NAME}>
              <p className={DETAIL_FIELD_VALUE_CLASS_NAME}>{t("noLinkedInvoice")}</p>
              <p className="mt-1 text-[13px] font-semibold leading-5 text-[color:var(--muted)]">
                {t("noLinkedWorkItems")}
              </p>
            </div>
          )}
        </section>
      </section>

      <ManualReconciliationDrawer
        key={transactionId}
        open={manualDrawerOpen}
        pcgCatalog={pcgCatalog}
        transaction={snapshot.transaction}
        onClose={() => setManualDrawerOpen(false)}
        onSaved={handleManualReconciliationSaved}
      />
    </div>
  );
}

function renderTransactionDetailSkeleton() {
  // AI 编辑注释：详情页骨架按最终 P08-A 对象页结构占位：
  // 顶部是流水对象标题与状态，下面是 statement facts 卡片，再下面是关联证据区域。
  // 这样慢网或 detail API 等待期间不会出现空白/单行 loading，也不会误展示任何业务结论。
  return (
    <section className={DETAIL_PAGE_STACK_CLASS_NAME}>
      <div className="space-y-3 px-1">
        <div className="flex flex-wrap items-center gap-3">
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-7 w-72 max-w-full`} />
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-6 w-20`} />
        </div>
        <div className={`${SKELETON_BLOCK_CLASS_NAME} h-5 w-64 max-w-full`} />
      </div>

      <section className="rounded-[8px] border border-white/90 bg-white/[0.94] p-4 shadow-[var(--shadow-card)]">
        <div className={`${SKELETON_BLOCK_CLASS_NAME} h-5 w-44`} />
        <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-3 h-5 w-96 max-w-full`} />
        <div className={STATEMENT_FACT_LIST_CLASS_NAME}>
          {Array.from({ length: 6 }, (_, index) => (
            <div className={STATEMENT_FACT_ROW_CLASS_NAME} key={`transaction-detail-fact-skeleton-${index}`}>
              <div className={`${SKELETON_BLOCK_CLASS_NAME} h-4 w-28`} />
              <div className={`${SKELETON_BLOCK_CLASS_NAME} h-5 w-full`} />
            </div>
          ))}
        </div>
      </section>

      <section className="space-y-4 px-1">
        <div className={`${SKELETON_BLOCK_CLASS_NAME} h-5 w-56`} />
        <div className={`${SKELETON_BLOCK_CLASS_NAME} h-5 w-[520px] max-w-full`} />
        <div className={LINKED_EVIDENCE_EMPTY_CLASS_NAME}>
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-5 w-80 max-w-full`} />
          <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-2 h-4 w-60 max-w-full`} />
        </div>
      </section>
    </section>
  );
}

function getTransactionStatusBadgeClassName(variant: "default" | "success" | "warning") {
  switch (variant) {
    case "warning":
      return "inline-flex h-6 shrink-0 items-center rounded-pill border border-[rgba(255,177,71,0.55)] bg-[rgba(255,248,237,0.92)] px-2.5 text-[12px] font-semibold text-[color:var(--warning-foreground)]";
    case "success":
      return "inline-flex h-6 shrink-0 items-center rounded-pill border border-[rgba(55,198,121,0.5)] bg-[rgba(236,252,243,0.92)] px-2.5 text-[12px] font-semibold text-[color:var(--success-foreground)]";
    case "default":
      return "inline-flex h-6 shrink-0 items-center rounded-pill border border-[rgba(47,124,246,0.48)] bg-[rgba(242,247,255,0.92)] px-2.5 text-[12px] font-semibold text-[color:var(--accent)]";
  }
}

function getManualActionLabel(
  key: "allocation" | "classification" | "reconciliation",
  t: ReturnType<typeof useTranslations>,
) {
  switch (key) {
    case "classification":
      return t("classificationDetail");
    case "reconciliation":
      return t("reconciliation");
    case "allocation":
      return t("amount");
  }
}

function formatConfidence(value: number | null | undefined) {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return "—";
  }
  return `${Math.round(value * 100)}%`;
}

function getErrorMessage(error: unknown, fallback: string) {
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
}
