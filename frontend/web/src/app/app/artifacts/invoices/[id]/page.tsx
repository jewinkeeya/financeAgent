import { startTransition, useEffect, useMemo, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { useWorkspaceAssistantArtifactContext } from "@/components/workspace/workspace-assistant-artifact-context";
import { InvoiceDocumentSheet } from "@/components/workspace/invoice-document-sheet";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import { requestBlob } from "@/lib/api-client";
import {
  readInvoiceDetailApprovalTicketId,
  resolveInvoiceDetailBackLink,
  type InvoiceDetailBackLinkSource,
} from "@/lib/invoice-detail-navigation";
import { getInvoiceDetailViewModel, type InvoiceDetailViewModel } from "@/lib/invoices-display";
import { fetchInvoiceDetail, type InvoiceDetailRecord } from "@/lib/invoices-api";
import { buildInvoiceWorkspaceArtifactContext } from "@/lib/workspace-assistant-context";
import { NotFoundPage } from "@/pages/not-found-page";

type InvoiceDetailLoadState =
  | { status: "loading" }
  | { status: "error" }
  | { detail: InvoiceDetailRecord; status: "ready" };

const INVOICE_DETAIL_FACT_FLOW_CLASS_NAME = "mt-3 grid grid-cols-1 gap-x-8 gap-y-3 md:grid-cols-2";
const INVOICE_DETAIL_FACT_ITEM_CLASS_NAME =
  "grid grid-cols-[max-content_minmax(0,1fr)] items-baseline gap-2";
const INVOICE_DETAIL_FACT_LABEL_CLASS_NAME =
  "shrink-0 whitespace-nowrap text-[14px] font-semibold leading-5 text-[color:var(--muted)]";
const INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME =
  "animate-pulse rounded-[8px] bg-[rgba(140,152,179,0.18)]";

export default function InvoiceDetailPage() {
  const { id } = useParams();
  const [searchParams] = useSearchParams();
  const locale = useLocale();
  const t = useTranslations("artifacts.invoices");
  const tApproval = useTranslations("approval");
  const tTransactions = useTranslations("artifacts.transactions");
  const [loadState, setLoadState] = useState<InvoiceDetailLoadState>({ status: "loading" });
  const [isDownloadingOriginal, setIsDownloadingOriginal] = useState(false);

  useEffect(() => {
    if (!id) {
      setLoadState({ status: "error" });
      return;
    }

    const invoiceId = id;
    let active = true;
    const approvalTicketId = readInvoiceDetailApprovalTicketId(searchParams);

    async function loadInvoiceDetail() {
      try {
        const detail = await fetchInvoiceDetail(invoiceId, { approvalTicketId });
        if (!active) {
          return;
        }

        startTransition(() => {
          setLoadState({ detail, status: "ready" });
        });
      } catch {
        if (!active) {
          return;
        }

        startTransition(() => {
          setLoadState({ status: "error" });
        });
      }
    }

    void loadInvoiceDetail();
    return () => {
      active = false;
    };
  }, [id, searchParams]);

  const detailView = useMemo(
    () =>
      loadState.status === "ready"
        ? getInvoiceDetailViewModel({
            detail: loadState.detail,
            locale,
            t,
          })
        : null,
    [loadState, locale, t],
  );
  const backLink = useMemo(
    () => resolveInvoiceDetailBackLink(searchParams),
    [searchParams],
  );
  const assistantArtifactContext = useMemo(() => {
    if (loadState.status !== "ready" || detailView == null) {
      return null;
    }

    // AI 编辑注释：右侧助手需要知道“当前正在复核哪张凭证”，但这个上下文
    // 必须来自后端 detail read model 与页面 view model，不能从 DOM 文本或聊天历史抓取。
    return buildInvoiceWorkspaceArtifactContext({
      detail: loadState.detail,
      detailView,
    });
  }, [detailView, loadState]);

  useWorkspaceAssistantArtifactContext(assistantArtifactContext);

  if (loadState.status === "loading") {
    return renderInvoiceDetailSkeleton();
  }

  if (loadState.status === "error" || detailView == null) {
    return <NotFoundPage />;
  }

  const readyDetailView = detailView;

  // AI 编辑注释：发票详情既可能被直接打开，也可能从审批详情、流水详情里的证据对象跳入。
  // 页面自身不再写死“返回到发票列表”，而是统一消费 URL 中受控来源参数解析出的 backLink，
  // 让上游对象页在查看完原件后还能回到原上下文继续处理。
  // AI 编辑注释：详情页进入 ready 态后，只编排“复核信息、行项目、原件预览”的纵向顺序。
  // 真实详情获取已经前置到异步 effect，这里不再从本地 demo data 同步构造假记录。
  async function handleDownloadOriginal() {
    if (isDownloadingOriginal) {
      return;
    }

    setIsDownloadingOriginal(true);
    try {
      // AI 编辑注释：source_file 下载接口需要 session header，裸 a[href] 不能携带。
      // 下载也先走鉴权 blob 请求，再触发浏览器本地下载，保证和右侧预览同一条链路。
      const originalBlob = await requestBlob(readyDetailView.documentPreview.downloadUrl);
      downloadBlobAsFile({
        blob: originalBlob,
        fileName: readyDetailView.documentPreview.fileName,
      });
    } catch {
      // AI 编辑注释：失败时不要回退到裸开 URL，那会继续丢 session header。
      // 后续如需用户提示，应接入统一 toast，而不是在详情页硬编码错误文案。
    } finally {
      setIsDownloadingOriginal(false);
    }
  }

  return (
    <div className="space-y-4">
      <section className="space-y-4">
        <div className="space-y-3 px-1">
          <Link
            className="inline-flex items-center gap-3 text-base font-bold text-[color:var(--muted)] transition hover:text-[color:var(--accent)]"
            to={backLink.href}
          >
            <span aria-hidden="true" className="text-xl leading-none">
              ←
            </span>
            <span>{getInvoiceDetailBackLinkLabel(backLink.source, t, tApproval, tTransactions)}</span>
          </Link>

          <div className="space-y-2">
            <h1 className="min-w-0 break-words text-[20px] font-extrabold tracking-[-0.03em] text-[color:var(--ink)]">
              {detailView.supplierName}
            </h1>
            <p className="text-[13px] font-semibold text-[color:var(--muted)]">{detailView.headerMeta}</p>
          </div>
        </div>

        <div className="space-y-4">
          <section className="rounded-[8px] border border-white/92 bg-white/[0.95] p-4 shadow-[var(--shadow-card)]">
            <h2 className="text-[16px] font-extrabold tracking-normal text-[color:var(--ink)]">
              {t("extractedTitle")}
            </h2>

            {/* AI 编辑注释：Extracted information 是财务复核时最常扫的字段清单；
                字段顺序与“是否允许单行/整行展示”都由 display helper 决定，
                页面只消费这些版式语义，避免把某个 label 的特判散落在 JSX 里。 */}
            <div className={INVOICE_DETAIL_FACT_FLOW_CLASS_NAME}>
              {detailView.summaryRows.map((row) => (
                <div className={getSummaryItemClassName(row.layout)} key={row.label}>
                  <p className={INVOICE_DETAIL_FACT_LABEL_CLASS_NAME}>{row.label}</p>
                  <p className={getSummaryValueClassName(row)}>{row.value}</p>
                </div>
              ))}
            </div>
          </section>

          <section className="rounded-[8px] border border-white/92 bg-white/[0.95] p-4 shadow-[var(--shadow-card)]">
            <h2 className="text-[16px] font-extrabold tracking-normal text-[color:var(--ink)]">
              {t("lineItemsTitle")}
            </h2>

            <div className="mt-3 overflow-hidden rounded-[8px] border border-[rgba(218,228,246,0.85)]">
              {/* AI 编辑注释：欧洲发票行项目可能出现多税率，Tax rate 需要和单价/金额同列展示；
                  这里仍由 view model 提供只读展示值，页面不根据金额反推税率。 */}
              <div className="grid grid-cols-[minmax(0,1.55fr)_64px_92px_92px_112px] gap-3 bg-[color:var(--surface)] px-4 py-3 text-sm font-extrabold text-[color:var(--muted)]">
                <p>{t("description")}</p>
                <p className="text-right">{t("quantity")}</p>
                <p className="text-right">{t("unit")}</p>
                <p className="text-right">{t("taxRate")}</p>
                <p className="text-right">{t("amount")}</p>
              </div>

              {detailView.lineItems.length > 0 ? (
                detailView.lineItems.map((lineItem, index) => (
                  <div
                    className="grid grid-cols-[minmax(0,1.55fr)_64px_92px_92px_112px] gap-3 border-t border-[rgba(218,228,246,0.72)] px-4 py-3 text-[14px] font-semibold text-[color:var(--ink)]"
                    key={`${lineItem.description}-${index}`}
                  >
                    <p>{lineItem.description}</p>
                    <p className="text-right">{lineItem.quantity}</p>
                    <p className="text-right">{lineItem.unit}</p>
                    <p className="text-right">{lineItem.taxRate}</p>
                    <p className="text-right">{lineItem.amount}</p>
                  </div>
                ))
              ) : (
                <div className="border-t border-[rgba(218,228,246,0.72)] px-4 py-3 text-[14px] font-semibold text-[color:var(--muted)]">
                  {t("lineItemsEmpty")}
                </div>
              )}
            </div>
          </section>

        </div>

        <div className="space-y-2">
          {/* AI 编辑注释：原件预览下挂在字段和行项目之后，下载入口跟随预览块右上角。
              这样桌面端不会再用空预览占据右栏，也避免把 OCR 字段压缩成竖排。 */}
          <div className="flex items-center justify-end">
            <button
              className="inline-flex text-[13px] font-semibold text-[color:var(--accent)] underline-offset-4 hover:underline disabled:cursor-not-allowed disabled:opacity-60"
              disabled={isDownloadingOriginal}
              onClick={handleDownloadOriginal}
              type="button"
            >
              {t("downloadOriginal")}
            </button>
          </div>

          <InvoiceDocumentSheet preview={detailView.documentPreview} />
        </div>
      </section>
    </div>
  );
}

function renderInvoiceDetailSkeleton() {
  // AI 编辑注释：详情页加载态沿用 ready 态的纵向复核骨架，
  // 依次预留字段核对、行项目表和原件预览，减少真实数据回填时的版面跳动。
  return (
    <div aria-hidden="true" className="space-y-4">
      <section className="space-y-4">
        <div className="space-y-3 px-1">
          <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-5 w-36`} />

          <div className="space-y-2">
            <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-6 w-full max-w-lg`} />
            <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-4 w-72 max-w-full`} />
          </div>
        </div>

        <div className="space-y-4">
          <section className="rounded-[8px] border border-white/92 bg-white/[0.95] p-4 shadow-[var(--shadow-card)]">
            <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-5 w-44`} />

            <div className={INVOICE_DETAIL_FACT_FLOW_CLASS_NAME}>
              {Array.from({ length: 7 }, (_, index) => (
                <div
                  className={getSummaryItemClassName(index === 6 ? "full-width" : "default")}
                  key={`invoice-fact-flow-skeleton-${index}`}
                >
                  <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-4 w-20`} />
                  <div
                    className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-4 ${
                      index === 6 ? "w-56" : "w-28"
                    }`}
                  />
                </div>
              ))}
            </div>
          </section>

          <section className="rounded-[8px] border border-white/92 bg-white/[0.95] p-4 shadow-[var(--shadow-card)]">
            <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-5 w-32`} />

            <div className="mt-3 overflow-hidden rounded-[8px] border border-[rgba(218,228,246,0.85)]">
              <div className="grid grid-cols-[minmax(0,1.55fr)_64px_92px_92px_112px] gap-3 bg-[color:var(--surface)] px-4 py-3">
                {Array.from({ length: 5 }, (_, index) => (
                  <div
                    className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-4 ${index === 0 ? "w-28" : "w-full"}`}
                    key={`invoice-line-head-skeleton-${index}`}
                  />
                ))}
              </div>

              {Array.from({ length: 3 }, (_, rowIndex) => (
                <div
                  className="grid grid-cols-[minmax(0,1.55fr)_64px_92px_92px_112px] gap-3 border-t border-[rgba(218,228,246,0.72)] px-4 py-3"
                  key={`invoice-line-row-skeleton-${rowIndex}`}
                >
                  <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-4 w-48 max-w-full`} />
                  <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-4 w-12 justify-self-end`} />
                  <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-4 w-20 justify-self-end`} />
                  <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-4 w-16 justify-self-end`} />
                  <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-4 w-24 justify-self-end`} />
                </div>
              ))}
            </div>
          </section>
        </div>

        <div className="space-y-2">
          <div className="flex items-center justify-end">
            <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-4 w-28`} />
          </div>

          <section className="min-h-[520px] flex-1 rounded-[8px] border border-white/92 bg-white/[0.95] p-4 shadow-[var(--shadow-card)]">
            <div className="mx-auto flex h-full max-w-lg flex-col gap-4 rounded-[8px] border border-[rgba(218,228,246,0.85)] bg-[color:var(--surface)] p-5">
              <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-6 w-40`} />
              <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} h-4 w-56 max-w-full`} />
              <div className={`${INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME} min-h-[420px] flex-1`} />
            </div>
          </section>
        </div>
      </section>
    </div>
  );
}

function getInvoiceDetailBackLinkLabel(
  source: InvoiceDetailBackLinkSource,
  tInvoices: ReturnType<typeof useTranslations>,
  tApproval: ReturnType<typeof useTranslations>,
  tTransactions: ReturnType<typeof useTranslations>,
) {
  // AI 编辑注释：返回文案必须和回跳来源保持一致，避免链接已经回到审批/流水详情，
  // 但按钮文案仍显示 “Back to invoices” 造成用户误解。这里按解析后的来源类型
  // 选择对应模块已有翻译，缺省仍回退到发票列表文案。
  if (source === "approvals") {
    return tApproval("backToApprovals");
  }

  if (source === "transactions") {
    return tTransactions("backToTransactions");
  }

  return tInvoices("backToInvoices");
}

function getSummaryItemClassName(layout: "default" | "full-width" | undefined) {
  // AI 编辑注释：整行字段的决策在 view model 中完成，这里只把 full-width 翻译成跨两列。
  // 这样商户名等长文本可以复用右侧空白，避免在卡片整体仍有空间时被困在半宽列里。
  return [INVOICE_DETAIL_FACT_ITEM_CLASS_NAME, layout === "full-width" ? "md:col-span-2" : ""]
    .filter(Boolean)
    .join(" ");
}

function getSummaryValueClassName(row: InvoiceDetailViewModel["summaryRows"][number]) {
  // AI 编辑注释：valueWrap 由 display helper 按字段语义给出。
  // 页面层只负责把“金额/日期保持单行”和“自然语言字段允许折行”的规则翻译成 className，
  // 不再在 JSX 里通过 label 名称做硬编码分支。
  const valueWrapClassName = row.valueWrap === "nowrap" ? "whitespace-nowrap" : "break-words";

  return row.emphasis === "strong"
    ? `min-w-0 ${valueWrapClassName} text-[14px] font-extrabold leading-5 text-[color:var(--ink)]`
    : `min-w-0 ${valueWrapClassName} text-[14px] font-semibold leading-5 text-[color:var(--ink)]`;
}

function downloadBlobAsFile({ blob, fileName }: { blob: Blob; fileName: string }) {
  // AI 编辑注释：下载只创建短生命周期 blob URL，不把原件内容持久化到前端状态里。
  // 触发浏览器下载后立刻释放，避免用户多次下载时堆积内存。
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");

  anchor.href = objectUrl;
  anchor.download = fileName;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();

  window.setTimeout(() => {
    URL.revokeObjectURL(objectUrl);
  }, 0);
}
