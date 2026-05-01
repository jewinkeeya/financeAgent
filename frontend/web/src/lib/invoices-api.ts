import { requestJson } from "@/lib/api-client";

export type InvoiceSourceFileRecord = {
  created_at: string;
  download_url: string;
  file_name: string;
  id: string;
  mime_type: string;
  preview_url: null | string;
};

export type InvoiceListRecord = {
  confirmation_status: string;
  currency: string;
  id: string;
  invoice_amount_minor: null | number;
  invoice_date: null | string;
  invoice_number: null | string;
  invoice_status: string;
  match_state: string;
  ocr_confidence: null | number;
  source_file: InvoiceSourceFileRecord;
  source_file_id: string;
  suggested_pcg_code: null | string;
  supplier_name: null | string;
  verification_status: string;
};

export type InvoiceListResponse = {
  items: InvoiceListRecord[];
  total: number;
};

export type InvoiceLineItemRecord = {
  amount_minor: null | number;
  description: string;
  quantity: null | number;
  tva_rate?: null | number;
  unit_price_minor: null | number;
};

export type InvoiceMatchedTransactionRecord = {
  amount_minor: null | number;
  bank_reference: null | string;
  booked_at: null | string;
  counterparty_name: null | string;
  currency: null | string;
  description: null | string;
  id: string;
  match_confidence: null | string;
  match_status: null | string;
  reconciliation_status: null | string;
  score: null | number;
};

export type InvoiceConfirmedFieldsRecord = {
  amount_ht?: null | number | string;
  amount_ttc?: null | number | string;
  category_id?: null | string;
  currency?: null | string;
  document_kind?: null | string;
  document_type?: null | string;
  due_date?: null | string;
  invoice_date?: null | string;
  invoice_number?: null | string;
  ocr_confidence?: null | number | string;
  pcg_account?: null | string;
  supplier_address?: null | string;
  supplier_name?: null | string;
  supplier_siren?: null | string;
  supplier_tva_no?: null | string;
  suggested_category_id?: null | string;
  suggested_pcg_code?: null | string;
  tva_amount?: null | number | string;
  tva_rate?: null | number | string;
};

export type InvoiceDetailRecord = {
  category_label: null | string;
  confirmed_fields: InvoiceConfirmedFieldsRecord | null;
  invoice: InvoiceListRecord;
  line_items: InvoiceLineItemRecord[];
  matched_transaction: InvoiceMatchedTransactionRecord | null;
};

export function buildInvoicesListPath() {
  return "/api/invoices";
}

export function buildInvoiceDetailPath(
  invoiceId: string,
  options?: { approvalTicketId?: null | string },
) {
  const basePath = `/api/invoices/${encodeURIComponent(invoiceId)}`;
  const approvalTicketId = options?.approvalTicketId?.trim();
  if (!approvalTicketId) {
    return basePath;
  }
  const params = new URLSearchParams({ approval_ticket_id: approvalTicketId });
  return `${basePath}?${params.toString()}`;
}

export async function fetchInvoices() {
  // AI 编辑注释：凭证列表必须固定读取正式 `/api/invoices`，
  // 这样页面数量、状态和原件链接都来自后端正式表，而不是浏览器内置演示数组。
  return requestJson<InvoiceListResponse>(buildInvoicesListPath());
}

export async function fetchInvoiceDetail(
  invoiceId: string,
  options?: { approvalTicketId?: null | string },
) {
  return requestJson<InvoiceDetailRecord>(buildInvoiceDetailPath(invoiceId, options));
}
