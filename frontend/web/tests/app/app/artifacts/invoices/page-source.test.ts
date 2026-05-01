import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("invoices workspace source contract", () => {
  it("renders the invoices page as a pure voucher list instead of the temporary workspace shell", () => {
    const pageSource = readProjectFile("src/app/app/artifacts/invoices/page.tsx");
    const displaySource = readProjectFile("src/lib/invoices-display.ts");

    // AI 编辑注释：这次修正的目标是把列表页收回到“凭证列表”本身。
    // OCR 只是凭证状态的一部分，不允许再把右侧常驻复核台、顶部统计卡、
    // OCR queue 主按钮等临时工作台逻辑继续留在列表页里。
    expect(pageSource).toContain("fetchInvoices");
    expect(pageSource).toContain("useEffect");
    expect(pageSource).toContain("loadState");
    expect(pageSource).toContain("getInvoiceListViewModel");
    expect(pageSource).toContain('import { ArtifactCatalogHeader } from "@/components/workspace/artifact-catalog-header";');
    expect(pageSource).not.toContain("useSearchParams");
    expect(pageSource).not.toContain("selectedTab");
    expect(pageSource).not.toContain("statusTabs.map");
    expect(pageSource).not.toContain('t("tabMatched")');
    expect(pageSource).not.toContain('t("tabUnmatched")');
    expect(pageSource).toContain("viewModel.items.map");
    expect(pageSource).not.toContain('variant={isActive ? "toolbarActive" : "toolbar"}');
    // AI 编辑注释：凭证列表的初始加载态必须先展示与最终列表一致的多行骨架，
    // 不能只给一段 loading 文案，否则用户会在首屏看到结构跳变。
    expect(pageSource).toContain("INVOICE_LIST_SKELETON_ROWS");
    expect(pageSource).toContain("INVOICE_LIST_SKELETON_BLOCK_CLASS_NAME");
    expect(pageSource).toContain("renderInvoiceListSkeleton");
    expect(pageSource).toContain("Array.from({ length: INVOICE_LIST_SKELETON_ROWS }");
    expect(pageSource).toContain("animate-pulse");
    expect(pageSource).not.toContain('t("common.loading")');
    expect(pageSource).not.toContain("item.invoiceNumber");
    expect(pageSource).toContain("readVoucherFileType");
    expect(pageSource).toContain("item.sourceFileName");
    // AI 编辑注释：列表页文件类型视觉应复用全站已引入的 Iconify 离线 lucide 图标，
    // 页面层只负责按 source_file 文件名选择 PDF / 图片 / 兜底三类语义，不再手写 SVG 或折角文件形状。
    expect(pageSource).toContain('from "@iconify/react/dist/offline"');
    expect(pageSource).toContain('from "@iconify-icons/lucide/file-text"');
    expect(pageSource).toContain('from "@iconify-icons/lucide/file-image"');
    expect(pageSource).toContain('from "@iconify-icons/lucide/file"');
    expect(pageSource).toContain("voucherFileIconNames");
    expect(pageSource).not.toContain("readVoucherFileFoldClassName");
    // AI 编辑注释：凭证列表是重复扫读区，供应商名和金额都跟随全站列表 16px 基准，
    // 不再用旧版 20/22px 的展示卡片字号。
    expect(pageSource).toContain('text-[16px] font-extrabold tracking-normal text-[color:var(--ink)]');
    expect(pageSource).not.toContain("text-[20px]");
    expect(pageSource).not.toContain("sm:text-[22px]");
    expect(pageSource).not.toContain("text-[30px]");
    expect(pageSource).not.toContain("text-[24px]");
    expect(pageSource).not.toContain("text-2xl");
    // AI 编辑注释：凭证列表只展示已确认凭证，列表项不再重复渲染 Confirmed 状态。
    // 右侧只保留金额这一项可扫描财务数据，状态口径留在后端筛选和异常链路里。
    expect(pageSource).not.toContain('import { Badge } from "@keeya/ui";');
    expect(pageSource).not.toContain('import { Badge, Button } from "@keeya/ui";');
    expect(pageSource).toContain("flex w-full shrink-0 justify-end lg:pl-6 sm:w-auto");
    expect(pageSource).toContain(
      "min-w-[7rem] text-right text-[16px] font-extrabold tracking-normal text-[color:var(--ink)] tabular-nums",
    );
    expect(pageSource).not.toContain("<Badge");
    expect(pageSource).not.toContain("item.statusDescription");
    expect(pageSource).not.toContain("item.statusLabel");
    expect(pageSource).not.toContain("item.statusVariant");
    expect(pageSource).not.toContain("min-h-12 min-w-[148px]");
    expect(pageSource).not.toContain("getStatusPillClassName");
    expect(pageSource).not.toContain('t("filter")');
    expect(pageSource).not.toContain('t("uploadVoucher")');
    expect(pageSource).not.toContain("useUploadTaskFlow");
    expect(pageSource).not.toContain("UploadTaskStatusPanel");
    expect(pageSource).not.toContain("summaryCards");
    expect(pageSource).not.toContain("selectedPanel");
    expect(pageSource).not.toContain('t("ocrQueue")');
    expect(pageSource).not.toContain("InvoiceDocumentPreview");
    expect(pageSource).not.toContain("InvoiceStatusPill");
    expect(pageSource).not.toContain("PageHeader");
    expect(pageSource).not.toContain("<table");
    expect(pageSource).not.toContain('t("ocrReviewDrawer")');
    expect(pageSource).not.toContain("workspace-demo-data");
    expect(displaySource).toContain("export function getInvoiceListViewModel");
    expect(displaySource).not.toContain("statusTabs");
    expect(displaySource).toContain("InvoiceListRecord");
    expect(displaySource).not.toContain("selectedPanel");
    expect(displaySource).not.toContain("summaryCards");
    expect(displaySource).not.toContain("workspace-demo-data");
  });

  it("keeps a separate detail route for deep review instead of collapsing everything into the list page", () => {
    const detailSource = readProjectFile("src/app/app/artifacts/invoices/[id]/page.tsx");
    const displaySource = readProjectFile("src/lib/invoices-display.ts");

    // AI 编辑注释：详情页的最新视觉结构要改成“信息卡、行项目、原件预览”纵向顺序。
    // 这样空预览不会继续占用桌面右栏，也不会把 OCR 字段挤成竖排。
    expect(detailSource).toContain("fetchInvoiceDetail");
    expect(detailSource).toContain("useEffect");
    expect(detailSource).toContain("loadState");
    expect(detailSource).toContain("getInvoiceDetailViewModel");
    expect(detailSource).toContain("InvoiceDocumentSheet");
    expect(detailSource).toContain("detailView.summaryRows.map");
    expect(detailSource).toContain("detailView.lineItems.map");
    // AI 编辑注释：详情页初始加载态要预留真实详情页的纵向复核结构，
    // 让字段区、行项目和原件预览在数据返回前已经稳定占位。
    expect(detailSource).toContain("INVOICE_DETAIL_SKELETON_BLOCK_CLASS_NAME");
    expect(detailSource).toContain("renderInvoiceDetailSkeleton");
    expect(detailSource).toContain("Array.from({ length: 7 }");
    expect(detailSource).toContain("Array.from({ length: 3 }");
    expect(detailSource).toContain("animate-pulse");
    expect(detailSource).not.toContain('t("common.loading")');
    expect(detailSource).not.toContain("detailView.matchedTransaction");
    expect(detailSource).not.toContain('t("matchingTitle")');
    expect(detailSource).not.toContain('t("matchingEmpty")');
    expect(detailSource).not.toContain('t("unmatch")');
    expect(detailSource).toContain("detailView.documentPreview");
    expect(detailSource).toContain("InvoiceDocumentSheet");
    expect(detailSource).toContain('section className="space-y-4"');
    expect(detailSource).not.toContain("xl:grid-cols-[minmax(0,1fr)_minmax(360px,0.82fr)]");
    expect(detailSource).not.toContain("xl:col-start-1 xl:row-start-2");
    expect(detailSource).not.toContain("xl:col-start-2 xl:row-start-2");
    // AI 编辑注释：下载链接跟随下挂的原件预览标题栏，避免再悬浮到右侧列外。
    expect(detailSource).toContain("flex items-center justify-end");
    expect(detailSource).not.toContain("absolute right-0 top-0");
    expect(detailSource).not.toContain("-translate-y-[calc(100%+0.5rem)]");
    expect(detailSource).not.toContain("mb-2 flex justify-end");
    // AI 编辑注释：凭证详情页只展示已归档确认凭证，顶部再放 Confirmed 徽标是重复信息。
    // 状态口径保留在列表和后端筛选里，详情页 header 不再占用右上角空间。
    expect(detailSource).not.toContain("getStatusBadgeClassName");
    expect(detailSource).not.toContain("detailView.statusLabel");
    expect(detailSource).not.toContain("detailView.statusVariant");
    expect(detailSource).toContain("requestBlob(readyDetailView.documentPreview.downloadUrl)");
    expect(detailSource).toContain("downloadBlobAsFile");
    expect(detailSource).not.toContain("href={detailView.documentPreview.downloadUrl}");
    // AI 编辑注释：发票详情页现在可能从审批详情、流水详情等上游对象页进入。
    // 因此返回入口不能再写死回 `/app/artifacts/invoices`，而是要读取受控来源参数，
    // 优先回到实际进入它的对象详情页；只有缺少来源时才回退到发票列表。
    expect(detailSource).toContain("useSearchParams");
    expect(detailSource).toContain("resolveInvoiceDetailBackLink");
    expect(detailSource).toContain("readInvoiceDetailApprovalTicketId");
    expect(detailSource).toContain("backLink.href");
    expect(detailSource).not.toContain('to="/app/artifacts/invoices"');
    // AI 编辑注释：详情页 extracted information 必须按 display helper 返回顺序做“两列流式布局”。
    // 也就是 row-major：第 1/2 个字段在第一行，第 3/4 个字段在第二行，不能再拆左列/右列。
    expect(detailSource).toContain("INVOICE_DETAIL_FACT_FLOW_CLASS_NAME");
    expect(detailSource).toContain("INVOICE_DETAIL_FACT_ITEM_CLASS_NAME");
    expect(detailSource).toContain("INVOICE_DETAIL_FACT_LABEL_CLASS_NAME");
    expect(detailSource).toContain("mt-3 grid grid-cols-1 gap-x-8 gap-y-3 md:grid-cols-2");
    expect(detailSource).toContain("grid grid-cols-[max-content_minmax(0,1fr)] items-baseline gap-2");
    expect(detailSource).not.toContain('INVOICE_DETAIL_FACT_FLOW_CLASS_NAME = "mt-3 flex flex-wrap');
    expect(detailSource).not.toContain("inline-flex max-w-full items-baseline gap-2");
    expect(detailSource).not.toContain("min-w-[220px]");
    expect(detailSource).toContain("whitespace-nowrap");
    expect(detailSource).not.toContain("splitSummaryRows");
    expect(detailSource).not.toContain("leftColumnRows");
    expect(detailSource).not.toContain("rightColumnRows");
    expect(detailSource).not.toContain("fullWidthRows");
    expect(detailSource).toContain("px-4 py-3 text-sm font-extrabold");
    expect(detailSource).toContain("px-4 py-3 text-[14px] font-semibold");
    expect(detailSource).not.toContain("space-y-5");
    expect(detailSource).not.toContain("grid grid-cols-[112px_minmax(0,1fr)] items-start gap-3");
    expect(detailSource).not.toContain("text-[40px]");
    expect(detailSource).not.toContain("sm:text-[48px]");
    expect(detailSource).not.toContain("pointer-events-none absolute opacity-0");
    expect(detailSource).not.toContain("PageHeader");
    expect(detailSource).not.toContain("WorkItemList");
    expect(detailSource).not.toContain("detailView.fieldGroups.map");
    expect(detailSource).not.toContain("detailView.quickActions.map");
    expect(detailSource).not.toContain('t("edit")');
    expect(detailSource).not.toContain("workspace-demo-data");
    expect(displaySource).toContain("export function getInvoiceDetailViewModel");
    expect(displaySource).toContain("summaryRows");
    expect(displaySource).toContain("lineItems");
    expect(displaySource).not.toContain("matchedTransaction");
    expect(displaySource).not.toContain("buildMatchedTransaction");
    expect(displaySource).not.toContain("matchScore");
    expect(displaySource).toContain("documentPreview");
    expect(displaySource).toContain("buildInvoiceDocumentPreview");
  });

  it("renders the detail preview as a real voucher image instead of a synthetic document sketch", () => {
    const previewSource = readProjectFile("src/components/workspace/invoice-document-sheet.tsx");
    const displaySource = readProjectFile("src/lib/invoices-display.ts");

    // AI 编辑注释：右侧区域必须是凭证图片本体，而不是页面自己拼出来的说明性排版。
    // 这里锁定图片渲染入口和图片资源字段，避免后续又回退成“看不出是什么”的占位块。
    expect(previewSource).toContain("<img");
    expect(previewSource).toContain("<object");
    expect(previewSource).toContain('preview.kind === "pdf"');
    expect(previewSource).toContain("requestBlob");
    expect(previewSource).toContain("URL.createObjectURL");
    expect(previewSource).toContain("URL.revokeObjectURL");
    expect(previewSource).toContain("preview.imageSrc");
    expect(previewSource).toContain("preview.imageAlt");
    expect(previewSource).toContain("preview.fileName");
    expect(previewSource).toContain("preview.mimeType");
    expect(previewSource).not.toContain("preview.metaRows.map");
    expect(displaySource).toContain("imageSrc");
    expect(displaySource).toContain("imageAlt");
    expect(displaySource).toContain("downloadUrl");
  });
});
