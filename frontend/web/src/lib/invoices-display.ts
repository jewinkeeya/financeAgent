import { buildApiUrl } from "@/lib/api-client";
import type { LocaleCode } from "@/i18n/locales";
import type { InvoiceDetailRecord, InvoiceListRecord } from "@/lib/invoices-api";

type InvoiceMessages = (key: string, values?: Record<string, number | string>) => string;

export type InvoiceStatusVariant = "default" | "success" | "warning";

export type InvoiceListViewModel = {
  items: InvoiceListItemViewModel[];
};

export type InvoiceListItemViewModel = {
  amount: string;
  href: string;
  id: string;
  invoiceNumber: string;
  metaLine: string;
  sourceFileMimeType: string;
  sourceFileName: string;
  statusDescription: string;
  statusLabel: string;
  statusVariant: InvoiceStatusVariant;
  supplierName: string;
};

export type InvoiceDetailViewModel = {
  documentPreview: {
    downloadUrl: string;
    fileName: string;
    imageAlt: string;
    imageSrc: string;
    kind: "file" | "image" | "pdf";
    mimeType: string;
  };
  headerMeta: string;
  lineItems: Array<{
    amount: string;
    description: string;
    quantity: string;
    taxRate: string;
    unit: string;
  }>;
  statusLabel: string;
  statusVariant: InvoiceStatusVariant;
  summaryRows: Array<{
    emphasis?: "default" | "strong";
    label: string;
    layout?: "default" | "full-width";
    value: string;
    valueWrap: "nowrap" | "wrap";
  }>;
  supplierName: string;
};

export function getInvoiceListViewModel({
  invoices,
  locale,
  t,
}: {
  invoices: InvoiceListRecord[];
  locale: LocaleCode;
  t: InvoiceMessages;
}): InvoiceListViewModel {
  // AI 编辑注释：凭证列表的展示真相现在来自后端 `/api/invoices`。
  // 这里仅负责把真实记录映射成页面所需的视觉字段，不再在前端拼装演示票据；
  // 单张凭证不承载银行流水匹配状态，因此列表始终返回完整归档集合，不做 Matched/Unmatched 筛选。
  const allItems = invoices.map((invoice) => buildInvoiceListItem(invoice, locale, t));

  return {
    items: allItems,
  };
}

export function getInvoiceDetailViewModel({
  detail,
  locale,
  t,
}: {
  detail: InvoiceDetailRecord;
  locale: LocaleCode;
  t: InvoiceMessages;
}): InvoiceDetailViewModel {
  const { invoice } = detail;
  const statusMeta = getInvoiceStatusMeta(invoice.verification_status, t);

  return {
    documentPreview: buildInvoiceDocumentPreview(detail),
    headerMeta: buildInvoiceHeaderMeta(invoice, locale, t),
    lineItems: buildInvoiceLineItems(detail, locale),
    statusLabel: statusMeta.label,
    statusVariant: statusMeta.variant,
    summaryRows: buildInvoiceSummaryRows(detail, locale, t),
    supplierName: invoice.supplier_name ?? invoice.invoice_number ?? invoice.source_file.file_name,
  };
}

function buildInvoiceHeaderMeta(
  invoice: InvoiceDetailRecord["invoice"],
  locale: LocaleCode,
  t: InvoiceMessages,
) {
  // AI 编辑注释：详情标题的主值在 OCR 缺少供应商时会回退到文件名，
  // 副标题因此改为 source_file 上传时间这个审计上下文，避免同一文件名在头部重复出现。
  // 上传时间来自后端 source_files.created_at，不参与财务字段确认或对账判断。
  return t("uploadedAt", {
    value: formatInvoiceUploadedAt(invoice.source_file.created_at, locale),
  });
}

function formatInvoiceUploadedAt(value: string, locale: LocaleCode) {
  const uploadedAt = new Date(value);
  if (Number.isNaN(uploadedAt.getTime())) {
    return value;
  }

  return new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(uploadedAt);
}

function buildInvoiceListItem(
  invoice: InvoiceListRecord,
  locale: LocaleCode,
  t: InvoiceMessages,
): InvoiceListItemViewModel {
  const statusMeta = getInvoiceStatusMeta(invoice.verification_status, t);

  return {
    amount: formatMinorCurrency(invoice.invoice_amount_minor, invoice.currency, locale),
    href: `/app/artifacts/invoices/${invoice.id}`,
    id: invoice.id,
    invoiceNumber: invoice.invoice_number ?? "",
    metaLine: buildInvoiceMetaLine(invoice),
    sourceFileMimeType: invoice.source_file.mime_type,
    sourceFileName: invoice.source_file.file_name,
    statusDescription: buildInvoiceStatusDescription(invoice.verification_status, t),
    statusLabel: statusMeta.label,
    statusVariant: statusMeta.variant,
    supplierName: invoice.supplier_name ?? invoice.invoice_number ?? invoice.source_file.file_name,
  };
}

function buildInvoiceMetaLine(invoice: InvoiceListRecord) {
  return [invoice.invoice_date, invoice.suggested_pcg_code, invoice.invoice_number]
    .filter((value): value is string => typeof value === "string" && value.trim() !== "")
    .join(" · ");
}

function buildInvoiceStatusDescription(verificationStatus: string, t: InvoiceMessages) {
  return verificationStatus === "WARN" ? t("confirmedWarningListFallback") : t("confirmedListFallback");
}

function buildInvoiceSummaryRows(
  detail: InvoiceDetailRecord,
  locale: LocaleCode,
  t: InvoiceMessages,
): InvoiceDetailViewModel["summaryRows"] {
  const { invoice } = detail;
  const confirmedFields = detail.confirmed_fields;
  const confirmedCurrency = readFirstString(confirmedFields?.currency) ?? invoice.currency;
  const amountTtc =
    formatConfirmedCurrencyAmount(confirmedFields?.amount_ttc, confirmedCurrency, locale)
    ?? formatMinorCurrency(invoice.invoice_amount_minor, invoice.currency, locale);

  // AI 编辑注释：欧洲市场下发票号、VAT/Tax ID 和供应商法定识别号是三类不同事实。
  // 详情页必须把它们拆开展示，不能再把 invoice_number 回填进 Tax ID；
  // 金额字段也统一按未知国家的通用 Tax wording 展示，法国 `TVA/TTC/HT` 只留给法语 locale。
  return [
    buildInvoiceSummaryRow({
      label: t("invoiceNumber"),
      value: readFirstString(confirmedFields?.invoice_number, invoice.invoice_number) ?? "—",
      valueWrap: "wrap",
    }),
    buildInvoiceSummaryRow({
      label: t("taxId"),
      value: readFirstString(confirmedFields?.supplier_tva_no, confirmedFields?.supplier_siren) ?? "—",
      valueWrap: "wrap",
    }),
    buildInvoiceSummaryRow({
      emphasis: "strong",
      label: t("amountTtc"),
      value: amountTtc,
      valueWrap: "nowrap",
    }),
    buildInvoiceSummaryRow({
      label: t("amountHt"),
      value: formatConfirmedCurrencyAmount(confirmedFields?.amount_ht, confirmedCurrency, locale) ?? "—",
      valueWrap: "nowrap",
    }),
    buildInvoiceSummaryRow({
      label: t("vat"),
      value: formatConfirmedCurrencyAmount(confirmedFields?.tva_amount, confirmedCurrency, locale) ?? "—",
      valueWrap: "nowrap",
    }),
    buildInvoiceSummaryRow({
      label: t("date"),
      value: readFirstString(confirmedFields?.invoice_date, invoice.invoice_date) ?? "—",
      valueWrap: "nowrap",
    }),
    buildInvoiceSummaryRow({
      label: t("category"),
      value:
        detail.category_label
        ?? readFirstString(
          invoice.suggested_pcg_code,
          confirmedFields?.suggested_pcg_code,
          confirmedFields?.pcg_account,
          confirmedFields?.category_id,
          confirmedFields?.suggested_category_id,
        )
        ?? "—",
      valueWrap: "wrap",
    }),
    buildInvoiceSummaryRow({
      label: t("merchantName"),
      layout: "full-width",
      value: readFirstString(confirmedFields?.supplier_name, invoice.supplier_name) ?? "—",
      valueWrap: "wrap",
    }),
  ];
}

function buildInvoiceSummaryRow({
  emphasis,
  label,
  layout = "default",
  value,
  valueWrap,
}: InvoiceDetailViewModel["summaryRows"][number]) {
  // AI 编辑注释：OCR 详情页的字段是否允许折行，取决于字段语义而不是视口偶然宽度。
  // 金额、日期这类复核主字段一旦被拆成两行会明显降低扫读效率，因此固定为单行；
  // 商户名这类自然语言字段允许折行，但需要在卡片里占满整行，避免右侧留白时仍被压成窄列。
  return {
    emphasis,
    label,
    value,
    valueWrap,
    ...(layout === "full-width" ? { layout } : {}),
  };
}

function buildInvoiceLineItems(detail: InvoiceDetailRecord, locale: LocaleCode) {
  return detail.line_items.map((item) => ({
    amount: formatMinorCurrency(item.amount_minor, detail.invoice.currency, locale),
    description: item.description,
    quantity: formatOptionalNumber(item.quantity),
    taxRate: formatTaxRate(item.tva_rate, locale) ?? "—",
    unit: formatMinorCurrency(item.unit_price_minor, detail.invoice.currency, locale),
  }));
}

function buildInvoiceDocumentPreview(detail: InvoiceDetailRecord): InvoiceDetailViewModel["documentPreview"] {
  const sourceFile = detail.invoice.source_file;
  const normalizedMimeType = sourceFile.mime_type.toLowerCase();

  return {
    downloadUrl: buildApiUrl(sourceFile.download_url),
    fileName: sourceFile.file_name,
    imageAlt: detail.invoice.supplier_name ?? sourceFile.file_name,
    imageSrc: buildApiUrl(sourceFile.preview_url ?? sourceFile.download_url),
    kind: readPreviewKind(normalizedMimeType),
    mimeType: normalizedMimeType,
  };
}

function readPreviewKind(mimeType: string): "file" | "image" | "pdf" {
  if (mimeType === "application/pdf") {
    return "pdf";
  }
  if (mimeType === "image/heic" || mimeType === "image/heif") {
    return "file";
  }
  if (mimeType.startsWith("image/")) {
    return "image";
  }
  return "file";
}

function getInvoiceStatusMeta(verificationStatus: string, t: InvoiceMessages) {
  if (verificationStatus === "WARN") {
    return { label: t("confirmedWithWarnings"), variant: "warning" as const };
  }
  if (verificationStatus === "PASS") {
    return { label: t("confirmed"), variant: "success" as const };
  }
  return { label: t("confirmed"), variant: "default" as const };
}

function formatMinorCurrency(amountMinor: null | number, currency: string, locale: LocaleCode) {
  if (amountMinor == null) {
    return "—";
  }
  return new Intl.NumberFormat(locale, {
    currency,
    style: "currency",
  }).format(amountMinor / 100);
}

function formatConfirmedCurrencyAmount(
  value: null | number | string | undefined,
  currency: string,
  locale: LocaleCode,
) {
  const amount = readConfirmedDecimal(value);
  if (amount == null) {
    return null;
  }
  return new Intl.NumberFormat(locale, {
    currency,
    style: "currency",
  }).format(amount);
}

function readConfirmedDecimal(value: null | number | string | undefined) {
  if (typeof value === "number") {
    return Number.isFinite(value) ? value : null;
  }
  if (typeof value !== "string") {
    return null;
  }
  const normalized = value.trim().replace(",", ".");
  if (!normalized) {
    return null;
  }
  const amount = Number(normalized);
  return Number.isFinite(amount) ? amount : null;
}

function formatTaxRate(value: null | number | string | undefined, locale: LocaleCode) {
  const rate = readConfirmedDecimal(value);
  if (rate == null) {
    return null;
  }
  // AI 编辑注释：OCR confirmed fields 保存的是 20 / 21 这类百分数值，
  // 不是 0.2 小数比例；这里用普通 decimal 样式拼 `%`，避免 Intl percent style 再乘 100。
  return `${new Intl.NumberFormat(locale, {
    maximumFractionDigits: 2,
    minimumFractionDigits: 0,
  }).format(rate)}%`;
}

function readFirstString(...values: Array<null | string | undefined>) {
  for (const value of values) {
    if (typeof value !== "string") {
      continue;
    }
    const normalized = value.trim();
    if (normalized) {
      return normalized;
    }
  }
  return null;
}

function formatOptionalNumber(value: null | number) {
  if (value == null) {
    return "—";
  }
  if (Number.isInteger(value)) {
    return String(value);
  }
  return value.toFixed(2);
}
