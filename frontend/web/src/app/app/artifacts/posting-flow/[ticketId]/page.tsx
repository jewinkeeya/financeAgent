"use client";

import { Link, useParams } from "react-router-dom";
import { useEffect, useState } from "react";
import { Button } from "@keeya/ui";

import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import { ApiError } from "@/lib/api-client";
import {
  fetchPostingFlowDetail,
  type PostingFlowDetailResponse,
  type PostingFlowTimelineEvent,
} from "@/lib/posting-flow-api";
import {
  formatPostingFlowAmount,
  formatPostingFlowApprovalStatus,
  formatPostingFlowDate,
  formatPostingFlowStageStatus,
  formatPostingFlowStageSummary,
  formatPostingFlowTimelineEventDescription,
  formatPostingFlowTimelineEventLabel,
  normalizePostingFlowStatus,
} from "@/lib/posting-flow-display";
import { NotFoundPage } from "@/pages/not-found-page";

const DETAIL_SURFACE_CLASS_NAME =
  "rounded-[8px] border border-[#ebe2d5] bg-white/[0.92] p-5 shadow-[0_20px_48px_rgba(15,23,42,0.05)] backdrop-blur-[6px]";
const DETAIL_SECTION_TITLE_CLASS_NAME = "text-[16px] font-extrabold tracking-normal text-[color:var(--ink)]";
const DETAIL_SECTION_DESCRIPTION_CLASS_NAME = "text-[14px] font-semibold leading-6 text-[color:var(--muted)]";
const DETAIL_FIELD_LABEL_CLASS_NAME = "text-[13px] font-semibold leading-5 text-[color:var(--muted)]";
const DETAIL_FIELD_VALUE_CLASS_NAME = "min-w-0 break-words text-[14px] font-semibold leading-5 text-[color:var(--ink)]";
const DETAIL_FIELD_GRID_CLASS_NAME = "mt-4 grid gap-x-8 gap-y-3 sm:grid-cols-2";
const DETAIL_FIELD_ROW_CLASS_NAME = "grid min-w-0 gap-1 sm:grid-cols-[150px_minmax(0,1fr)] sm:items-baseline";
const SKELETON_BLOCK_CLASS_NAME = "animate-pulse rounded-[8px] bg-[color:var(--surface)]";

export default function PostingFlowDetailPage() {
  const { ticketId } = useParams();
  const locale = useLocale();
  const t = useTranslations("artifacts.postingFlow");
  const [snapshot, setSnapshot] = useState<PostingFlowDetailResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);

  useEffect(() => {
    if (!ticketId) {
      setNotFound(true);
      return;
    }
    const currentTicketId = ticketId;
    let active = true;

    async function loadPostingFlowDetail() {
      // AI 编辑注释：详情页只读取 Posting Flow detail payload。
      // 审批、recognition、allocation、openItem、journal、reportReadiness 时间线都由后端给出，
      // 浏览器不根据金额或计数自行判断状态完成度。
      setIsLoading(true);
      try {
        const nextSnapshot = await fetchPostingFlowDetail(currentTicketId);
        if (!active) {
          return;
        }
        setSnapshot(nextSnapshot);
        setError(null);
        setNotFound(false);
      } catch (loadError) {
        if (!active) {
          return;
        }
        if (loadError instanceof ApiError && loadError.status === 404) {
          setNotFound(true);
        } else {
          setError(loadError instanceof Error ? loadError.message : t("loadError"));
        }
      } finally {
        if (active) {
          setIsLoading(false);
        }
      }
    }

    void loadPostingFlowDetail();

    return () => {
      active = false;
    };
  }, [ticketId, t]);

  if (notFound) {
    return <NotFoundPage />;
  }

  if (isLoading && !snapshot) {
    return (
      <div aria-busy="true" className="space-y-4">
        <BackLink t={t} />
        {renderDetailSkeleton()}
      </div>
    );
  }

  if (!snapshot) {
    return (
      <div className="space-y-4">
        <BackLink t={t} />
        <section className="rounded-[8px] border border-rose-200 bg-rose-50/70 p-4 shadow-[var(--shadow-card)]">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <p className="text-sm font-bold text-rose-700">{t("errorTitle")}</p>
              <p className="mt-1 text-sm font-semibold text-rose-700">{error ?? t("errorDescription")}</p>
            </div>
            <Button onClick={() => window.location.reload()} size="sm" type="button" variant="outline">
              {t("retry")}
            </Button>
          </div>
        </section>
      </div>
    );
  }

  const fallback = t("notAvailable");
  const amount = formatPostingFlowAmount(snapshot.approval.amount_minor, snapshot.approval.currency, locale);
  const approvalTitle = snapshot.approval.external_reference ?? snapshot.ticket_id;
  const approvalStatus = formatPostingFlowApprovalStatus(snapshot.approval.status, fallback, t);

  return (
    <div className="space-y-4">
      <BackLink t={t} />

      <section className={`${DETAIL_SURFACE_CLASS_NAME} overflow-hidden`}>
        <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
          <div>
            <p className="text-[13px] font-bold uppercase tracking-[0.18em] text-[#8c8376]">{t("title")}</p>
            <h1 className="mt-2 text-[30px] font-extrabold tracking-[-0.04em] text-[color:var(--ink)]">
              {approvalTitle}
            </h1>
            <p className="mt-2 max-w-3xl text-[14px] font-semibold leading-6 text-[#6d6457]">
              {t("detailDescription")}
            </p>
          </div>
          <StatusBadge status={snapshot.status} t={t} />
        </div>
        <div className="mt-4 grid gap-3 md:grid-cols-3">
          <HeroFact label={t("amount")} value={amount || fallback} />
          <HeroFact label={t("counterparty")} value={snapshot.counterparty_name ?? fallback} />
          <HeroFact label={t("updatedAtLabel")} value={snapshot.updated_at ? formatPostingFlowDate(snapshot.updated_at, locale) : fallback} />
        </div>
        <p className="mt-4 rounded-[8px] border border-amber-200 bg-amber-50/70 px-4 py-3 text-[13px] font-semibold leading-5 text-amber-800">
          {t("warningBoundary")}
        </p>
      </section>

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_360px]">
        <div className="space-y-4">
          <ObjectSection
            description={approvalStatus}
            fields={[
              [t("approval"), snapshot.approval.external_reference ?? snapshot.ticket_id],
              [t("amount"), amount || fallback],
              [t("updatedAtLabel"), formatPostingFlowDate(snapshot.approval.approved_at, locale) || fallback],
            ]}
            title={t("timeline.approval")}
          />
          <StageSection
            events={snapshot.timeline?.recognition}
            fallback={fallback}
            locale={locale}
            summary={snapshot.recognition_summary}
            t={t}
            title={t("timeline.recognition")}
          />
          <StageSection
            events={snapshot.timeline?.allocation}
            fallback={fallback}
            locale={locale}
            summary={snapshot.allocation_summary}
            t={t}
            title={t("timeline.allocation")}
          />
          <StageSection
            events={snapshot.timeline?.open_item}
            fallback={fallback}
            locale={locale}
            summary={snapshot.open_item_summary}
            t={t}
            title={t("timeline.openItem")}
          />
        </div>
        <div className="space-y-4">
          <StageSection
            events={snapshot.timeline?.settlement}
            fallback={fallback}
            locale={locale}
            summary={snapshot.settlement_summary}
            t={t}
            title={t("timeline.settlement")}
          />
          <StageSection
            events={snapshot.timeline?.journal}
            fallback={fallback}
            locale={locale}
            summary={snapshot.journal_summary}
            t={t}
            title={t("timeline.journal")}
          />
          <StageSection
            events={snapshot.timeline?.report_readiness}
            fallback={fallback}
            locale={locale}
            summary={snapshot.report_readiness_summary}
            t={t}
            title={t("timeline.reportReadiness")}
          />
        </div>
      </div>
    </div>
  );
}

function BackLink({ t }: { t: ReturnType<typeof useTranslations> }) {
  return (
    <div className="px-1">
      <Link
        className="inline-flex items-center gap-3 text-base font-bold text-[color:var(--muted)] transition hover:text-[color:var(--accent)]"
        to="/app/artifacts/posting-flow"
      >
        <span aria-hidden="true" className="text-xl leading-none">
          ←
        </span>
        <span>{t("backToPostingFlow")}</span>
      </Link>
    </div>
  );
}

function HeroFact({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/45 px-4 py-3">
      <p className={DETAIL_FIELD_LABEL_CLASS_NAME}>{label}</p>
      <p className="mt-1 text-[16px] font-extrabold text-[color:var(--ink)]">{value}</p>
    </div>
  );
}

function ObjectSection({
  description,
  fields,
  title,
}: {
  description: string;
  fields: Array<[string, string]>;
  title: string;
}) {
  return (
    <section className={DETAIL_SURFACE_CLASS_NAME}>
      <h2 className={DETAIL_SECTION_TITLE_CLASS_NAME}>{title}</h2>
      <p className={`${DETAIL_SECTION_DESCRIPTION_CLASS_NAME} mt-1`}>{description}</p>
      <dl className={DETAIL_FIELD_GRID_CLASS_NAME}>
        {fields.map(([label, value]) => (
          <div className={DETAIL_FIELD_ROW_CLASS_NAME} key={label}>
            <dt className={DETAIL_FIELD_LABEL_CLASS_NAME}>{label}</dt>
            <dd className={DETAIL_FIELD_VALUE_CLASS_NAME}>{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function StageSection({
  events,
  fallback,
  locale,
  summary,
  t,
  title,
}: {
  events: PostingFlowTimelineEvent[] | null | undefined;
  fallback: string;
  locale: ReturnType<typeof useLocale>;
  summary: PostingFlowDetailResponse["recognition_summary"];
  t: ReturnType<typeof useTranslations>;
  title: string;
}) {
  const displaySummary = formatPostingFlowStageSummary(summary, fallback, t);
  const statusLabel = formatPostingFlowStageStatus(summary?.status, fallback, t);

  return (
    <section className={DETAIL_SURFACE_CLASS_NAME}>
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 className={DETAIL_SECTION_TITLE_CLASS_NAME}>{title}</h2>
          <p className={`${DETAIL_SECTION_DESCRIPTION_CLASS_NAME} mt-1`}>{displaySummary}</p>
        </div>
        {summary?.status ? <span className="rounded-full border border-sky-200 bg-sky-50 px-2.5 py-1 text-[12px] font-extrabold text-sky-700">{statusLabel}</span> : null}
      </div>
      <div className="mt-4 grid gap-3">
        {events?.length
          ? events.map((event, index) => (
              <article className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/40 px-4 py-3" key={`${title}-${index}`}>
                <p className="text-[14px] font-extrabold text-[color:var(--ink)]">
                  {formatPostingFlowTimelineEventLabel(event, fallback, t)}
                </p>
                <p className="mt-1 text-[13px] font-semibold text-[#8c8376]">
                  {formatPostingFlowDate(event.happened_at, locale) || fallback}
                </p>
                {event.description ? (
                  <p className="mt-2 text-[13px] font-semibold leading-5 text-[#6d6457]">
                    {formatPostingFlowTimelineEventDescription(event.description, fallback, t)}
                  </p>
                ) : null}
              </article>
            ))
          : (
              <p className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/40 px-4 py-3 text-[13px] font-semibold text-[#8c8376]">
                {fallback}
              </p>
            )}
      </div>
    </section>
  );
}

function StatusBadge({ status, t }: { status: string; t: ReturnType<typeof useTranslations> }) {
  const normalizedStatus = normalizePostingFlowStatus(status);
  const className =
    normalizedStatus === "posted"
      ? "border-emerald-200 bg-emerald-50 text-emerald-700"
      : normalizedStatus === "reversed"
        ? "border-rose-200 bg-rose-50 text-rose-700"
        : normalizedStatus === "partially_posted"
          ? "border-amber-200 bg-amber-50 text-amber-700"
          : "border-sky-200 bg-sky-50 text-sky-700";

  return (
    <span className={`inline-flex rounded-full border px-3 py-1.5 text-[13px] font-extrabold ${className}`}>
      {t(`status.${normalizedStatus}`)}
    </span>
  );
}

function renderDetailSkeleton() {
  return (
    <div className="grid gap-4">
      <div className={`${SKELETON_BLOCK_CLASS_NAME} h-44`} />
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_360px]">
        <div className="space-y-4">
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-48`} />
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-48`} />
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-48`} />
        </div>
        <div className="space-y-4">
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-48`} />
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-48`} />
        </div>
      </div>
    </div>
  );
}
