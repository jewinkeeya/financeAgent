import { createElement, startTransition, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Icon, type IconifyIcon } from "@iconify/react/dist/offline";
import file from "@iconify-icons/lucide/file";
import fileImage from "@iconify-icons/lucide/file-image";
import fileText from "@iconify-icons/lucide/file-text";

import { ArtifactCatalogHeader } from "@/components/workspace/artifact-catalog-header";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import { getInvoiceListViewModel } from "@/lib/invoices-display";
import { fetchInvoices, type InvoiceListRecord } from "@/lib/invoices-api";

type InvoiceListLoadState =
  | { status: "loading" }
  | { message: string; status: "error" }
  | { items: InvoiceListRecord[]; status: "ready" };

type VoucherFileType = "FILE" | "HEIC" | "JPG" | "PDF" | "PNG";

const INVOICE_LIST_SKELETON_ROWS = 4;
const INVOICE_LIST_SKELETON_BLOCK_CLASS_NAME =
  "animate-pulse rounded-[8px] bg-[rgba(140,152,179,0.18)]";

// AI 编辑注释：这里登记列表页允许使用的 Iconify lucide glyph 名称，
// 让测试可以锁定“复用图标库”的约束，同时把运行时映射限制在 PDF、图片、未知文件三类。
const voucherFileIconNames = {
  file: "lucide:file",
  image: "lucide:file-image",
  pdf: "lucide:file-text",
} as const;

type VoucherFileIconKind = keyof typeof voucherFileIconNames;

const voucherFileIconMap: Record<VoucherFileIconKind, IconifyIcon> = {
  file,
  image: fileImage,
  pdf: fileText,
};

export default function InvoicesPage() {
  // AI 编辑注释：列表页从这里开始只维护真实接口的加载生命周期。
  // 金额格式化和状态文案都继续委托给 display helper，避免页面层再次散落业务映射。
  // 凭证是审批单证据，不是直接和银行流水匹配的对象，因此页面不再维护 Matched/Unmatched 筛选。
  const locale = useLocale();
  const t = useTranslations("artifacts.invoices");
  const [loadState, setLoadState] = useState<InvoiceListLoadState>({ status: "loading" });
  const viewModel = useMemo(
    () =>
      loadState.status === "ready"
        ? getInvoiceListViewModel({
            invoices: loadState.items,
            locale,
            t,
          })
        : null,
    [loadState, locale, t],
  );

  useEffect(() => {
    let active = true;

    async function loadInvoices() {
      try {
        const response = await fetchInvoices();
        if (!active) {
          return;
        }

        startTransition(() => {
          setLoadState({ items: response.items, status: "ready" });
        });
      } catch (error) {
        if (!active) {
          return;
        }

        startTransition(() => {
          setLoadState({
            message: error instanceof Error ? error.message : "",
            status: "error",
          });
        });
      }
    }

    void loadInvoices();
    return () => {
      active = false;
    };
  }, []);

  return (
    <div aria-busy={loadState.status === "loading"} className="space-y-4">
      <ArtifactCatalogHeader title={t("title")} />

      {loadState.status === "loading" ? renderInvoiceListSkeleton() : null}

      {loadState.status === "error" ? (
        <section className="rounded-[8px] border border-[rgba(239,109,75,0.18)] bg-white/[0.92] px-5 py-4 shadow-[var(--shadow-card)]">
          <p className="text-base font-extrabold text-[color:var(--ink)]">{t("emptyFilteredTitle")}</p>
          <p className="mt-2 max-w-2xl text-sm font-semibold leading-6 text-rose-700">
            {loadState.message || t("emptyFilteredDescription")}
          </p>
        </section>
      ) : null}

      {loadState.status === "ready" && viewModel && viewModel.items.length > 0 ? (
        <section className="space-y-3">
          {viewModel.items.map((item) => (
            <Link
              className="group block rounded-[8px] border border-white/88 bg-[linear-gradient(180deg,rgba(255,255,255,0.92)_0%,rgba(239,245,255,0.95)_100%)] px-5 py-5 shadow-[var(--shadow-soft)] transition hover:-translate-y-0.5 hover:shadow-[var(--shadow-card)] sm:px-5"
              key={item.id}
              to={item.href}
            >
              <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
                <div className="flex min-w-0 items-start gap-4">
                  {/* AI 编辑注释：左侧图标位继续只表达原件文件类型，
                      但当前文件名已经来自真实 source_file 元数据，而不是本地 demo 文件。 */}
                  <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-[8px] border border-white/90 bg-white/94 shadow-[var(--shadow-soft)]">
                    <VoucherFileTypeIcon fileName={item.sourceFileName} />
                  </div>

                  <div className="min-w-0 space-y-2">
                    <h2 className="text-[16px] font-extrabold tracking-normal text-[color:var(--ink)]">
                      {item.supplierName}
                    </h2>
                    <p className="text-sm font-semibold leading-6 text-[color:var(--muted)]">{item.metaLine}</p>
                  </div>
                </div>

                {/* AI 编辑注释：凭证列表后端已经只返回确认后的凭证，
                    因此列表项右侧只保留金额，不再逐条重复 Confirmed 状态。 */}
                <div className="flex w-full shrink-0 justify-end lg:pl-6 sm:w-auto">
                  <p className="min-w-[7rem] text-right text-[16px] font-extrabold tracking-normal text-[color:var(--ink)] tabular-nums">
                    {item.amount}
                  </p>
                </div>
              </div>
            </Link>
          ))}
        </section>
      ) : null}

      {loadState.status === "ready" && viewModel && viewModel.items.length === 0 ? (
        <section className="rounded-[8px] border border-white/88 bg-white/[0.92] px-5 py-4 shadow-[var(--shadow-card)]">
          <p className="text-base font-extrabold text-[color:var(--ink)]">{t("emptyFilteredTitle")}</p>
          <p className="mt-2 max-w-xl text-sm font-semibold leading-6 text-[color:var(--muted)]">
            {t("emptyFilteredDescription")}
          </p>
        </section>
      ) : null}
    </div>
  );
}

function renderInvoiceListSkeleton() {
  // AI 编辑注释：凭证列表的加载态按最终列表卡片逐行预占位，
  // 让图标、供应商/元信息、金额和状态列在接口返回前就保持稳定扫描线。
  return (
    <section aria-hidden="true" className="space-y-3">
      {Array.from({ length: INVOICE_LIST_SKELETON_ROWS }, (_, index) => (
        <article
          className="rounded-[8px] border border-white/88 bg-[linear-gradient(180deg,rgba(255,255,255,0.92)_0%,rgba(239,245,255,0.95)_100%)] px-5 py-5 shadow-[var(--shadow-soft)] sm:px-5"
          key={`invoice-list-skeleton-${index}`}
        >
          <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
            <div className="flex min-w-0 items-start gap-4">
              <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-[8px] border border-white/90 bg-white/94 shadow-[var(--shadow-soft)]">
                <div className={`${INVOICE_LIST_SKELETON_BLOCK_CLASS_NAME} h-8 w-8`} />
              </div>

              <div className="min-w-0 flex-1 space-y-2">
                <div className={`${INVOICE_LIST_SKELETON_BLOCK_CLASS_NAME} h-4 w-56 max-w-full`} />
                <div className={`${INVOICE_LIST_SKELETON_BLOCK_CLASS_NAME} h-3.5 w-64 max-w-full`} />
              </div>
            </div>

            <div className="flex w-full shrink-0 justify-end lg:pl-6 sm:w-auto">
              <div className={`${INVOICE_LIST_SKELETON_BLOCK_CLASS_NAME} h-4 min-w-[7rem]`} />
            </div>
          </div>
        </article>
      ))}
    </section>
  );
}

function VoucherFileTypeIcon({ fileName }: { fileName: string }) {
  const fileType = readVoucherFileType(fileName);
  const iconKind = readVoucherFileIconKind(fileType);
  const badgeClassName = readVoucherFileBadgeClassName(fileType);

  return (
    <span className="relative flex h-8 w-8 items-center justify-center" aria-hidden="true">
      {createElement(Icon, {
        className: `h-7 w-7 ${readVoucherFileIconClassName(iconKind)}`,
        height: 28,
        icon: voucherFileIconMap[iconKind],
        ssr: true,
        width: 28,
      })}
      <span
        className={`absolute -bottom-1 -right-1 min-w-5 rounded-[5px] border px-1 py-0.5 text-center text-[6px] font-black uppercase leading-none ${badgeClassName}`}
      >
        {fileType}
      </span>
    </span>
  );
}

function readVoucherFileType(fileName: string): VoucherFileType {
  const normalizedFileName = fileName.trim().toLowerCase();

  if (normalizedFileName.endsWith(".pdf")) {
    return "PDF";
  }
  if (normalizedFileName.endsWith(".png")) {
    return "PNG";
  }
  if (normalizedFileName.endsWith(".heic") || normalizedFileName.endsWith(".heif")) {
    return "HEIC";
  }
  if (normalizedFileName.endsWith(".jpg") || normalizedFileName.endsWith(".jpeg")) {
    return "JPG";
  }

  return "FILE";
}

function readVoucherFileIconKind(fileType: VoucherFileType): VoucherFileIconKind {
  // AI 编辑注释：Iconify 图标只承载“PDF、图片、未知文件”三类视觉语义，
  // 具体扩展名继续放在小 badge 内，避免为 JPG/PNG/HEIC 维护多套近似图标。
  switch (fileType) {
    case "PDF":
      return "pdf";
    case "PNG":
    case "HEIC":
    case "JPG":
      return "image";
    case "FILE":
      return "file";
  }
}

function readVoucherFileIconClassName(iconKind: VoucherFileIconKind) {
  // AI 编辑注释：图标颜色仍使用现有设计 token，不在列表页引入新的色板；
  // 文件类型差异由 Iconify glyph 和 badge 共同表达，保持重复列表的低噪音。
  if (iconKind === "pdf") {
    return "text-[color:var(--danger)]";
  }
  if (iconKind === "image") {
    return "text-[color:var(--accent)]";
  }
  return "text-[color:var(--muted)]";
}

function readVoucherFileBadgeClassName(fileType: VoucherFileType) {
  if (fileType === "PDF") {
    return "border-[rgba(239,109,75,0.26)] bg-[color:var(--danger-soft)] text-[color:var(--danger)]";
  }
  if (fileType === "FILE") {
    return "border-[rgba(140,152,179,0.22)] bg-[rgba(140,152,179,0.10)] text-[color:var(--muted)]";
  }
  return "border-[rgba(47,124,246,0.24)] bg-[rgba(47,124,246,0.08)] text-[color:var(--accent)]";
}
