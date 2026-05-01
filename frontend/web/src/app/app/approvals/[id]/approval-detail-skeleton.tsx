const DETAIL_CARD_CLASS_NAME =
  "rounded-[8px] border border-white/90 bg-white/[0.94] p-5 shadow-[0_16px_36px_rgba(56,86,151,0.09)]";
const SKELETON_BLOCK_CLASS_NAME = "animate-pulse rounded-[8px] bg-[#e8edf7]";
const DETAIL_FACT_FLOW_CLASS_NAME = "mt-4 grid grid-cols-1 gap-x-8 gap-y-4 sm:grid-cols-2";

type ApprovalSkeletonTranslator = (key: string) => string;

export function renderApprovalDetailSkeleton(t: ApprovalSkeletonTranslator) {
  // 骨架屏单独放在小文件里，主详情页就只保留审批状态、动作和材料逻辑。
  // 加载态不填任何假金额或假申请人，避免用户在数据回来前误读业务事实。
  const summaryFields = Array.from({ length: 6 }, (_, index) => index);
  const timelineRows = Array.from({ length: 3 }, (_, index) => index);
  const evidenceRows = Array.from({ length: 2 }, (_, index) => index);

  return (
    <div aria-busy={true} aria-live="polite" className="space-y-4">
      <div className="space-y-3 px-1">
        <div className={`${SKELETON_BLOCK_CLASS_NAME} h-5 w-40`} />
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 space-y-2">
            <div className={`${SKELETON_BLOCK_CLASS_NAME} h-7 w-56 max-w-full`} />
            <div className={`${SKELETON_BLOCK_CLASS_NAME} h-4 w-72 max-w-full`} />
          </div>
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-8 w-28 rounded-full`} />
        </div>
      </div>
      <span className="sr-only">{t("common.loading")}</span>

      <section className={DETAIL_CARD_CLASS_NAME}>
        <h2 className="text-base font-extrabold text-[color:var(--ink)]">
          {t("approvalInformation")}
        </h2>
        <div className={DETAIL_FACT_FLOW_CLASS_NAME}>
          {summaryFields.map((fieldIndex) => (
            <div key={`approval-summary-skeleton-${fieldIndex}`}>
              <div className={`${SKELETON_BLOCK_CLASS_NAME} h-3 w-24`} />
              <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-2 h-5 w-36`} />
            </div>
          ))}
        </div>
        <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-5 h-28 w-full`} />
      </section>

      <section className={DETAIL_CARD_CLASS_NAME}>
        <h2 className="text-base font-extrabold text-[color:var(--ink)]">
          {t("voucherInformation")}
        </h2>
        <div className="mt-4 grid gap-3">
          {evidenceRows.map((rowIndex) => (
            <div
              className="grid gap-4 rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)] px-4 py-3 md:grid-cols-[auto_minmax(0,1fr)_minmax(0,1.35fr)_auto] md:items-center"
              key={`voucher-information-skeleton-${rowIndex}`}
            >
              <div className={`${SKELETON_BLOCK_CLASS_NAME} h-12 w-12`} />
              <div>
                <div className={`${SKELETON_BLOCK_CLASS_NAME} h-5 w-48 max-w-full`} />
                <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-2 h-4 w-36 max-w-full`} />
              </div>
              <div>
                <div className={`${SKELETON_BLOCK_CLASS_NAME} h-5 w-56 max-w-full`} />
                <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-2 h-4 w-44 max-w-full`} />
              </div>
              <div className={`${SKELETON_BLOCK_CLASS_NAME} h-8 w-24 rounded-full`} />
            </div>
          ))}
        </div>
      </section>

      <section className={DETAIL_CARD_CLASS_NAME}>
        <h2 className="text-base font-extrabold text-[color:var(--ink)]">{t("approvalActions")}</h2>
        <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-4 h-28 w-full`} />
        <div className="mt-4 flex flex-wrap gap-3">
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-10 w-24`} />
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-10 w-24`} />
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-10 w-24`} />
          <div className={`${SKELETON_BLOCK_CLASS_NAME} h-10 w-52`} />
        </div>
      </section>

      <section className={DETAIL_CARD_CLASS_NAME}>
        <h2 className="text-base font-extrabold text-[color:var(--ink)]">{t("processProgress")}</h2>
        <div className="mt-5 overflow-x-auto pb-1">
          <div className="grid w-full grid-cols-4">
            {timelineRows.map((rowIndex) => (
              <div className="relative px-2 text-center" key={`timeline-skeleton-${rowIndex}`}>
                {rowIndex < timelineRows.length - 1 ? (
                  <div className={`${SKELETON_BLOCK_CLASS_NAME} absolute left-1/2 right-[-50%] top-[15px] h-0.5`} />
                ) : null}
                <div className={`${SKELETON_BLOCK_CLASS_NAME} relative z-10 mx-auto h-8 w-8 rounded-full`} />
                <div className={`${SKELETON_BLOCK_CLASS_NAME} mx-auto mt-3 h-4 w-24 max-w-full`} />
                <div className={`${SKELETON_BLOCK_CLASS_NAME} mx-auto mt-2 h-3 w-20 max-w-full`} />
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className={DETAIL_CARD_CLASS_NAME}>
        <h2 className="text-base font-extrabold text-[color:var(--ink)]">{t("auditTrail")}</h2>
        <div className="mt-5 grid gap-5">
          {timelineRows.map((rowIndex) => (
            <div
              className="grid grid-cols-[32px_minmax(0,1fr)_120px] gap-3"
              key={`audit-trail-skeleton-${rowIndex}`}
            >
              <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-1 h-6 w-6 rounded-full`} />
              <div>
                <div className={`${SKELETON_BLOCK_CLASS_NAME} h-3 w-40 max-w-full`} />
                <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-2 h-5 w-72 max-w-full`} />
                <div className={`${SKELETON_BLOCK_CLASS_NAME} mt-2 h-4 w-56 max-w-full`} />
              </div>
              <div className={`${SKELETON_BLOCK_CLASS_NAME} h-7 w-28 rounded-full`} />
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
