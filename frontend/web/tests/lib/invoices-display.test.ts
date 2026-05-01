import { describe, expect, it } from "vitest";

import { createTranslator } from "../../src/i18n/translator";
import { getInvoiceDetailViewModel, getInvoiceListViewModel } from "../../src/lib/invoices-display";
import type { InvoiceDetailRecord, InvoiceListRecord } from "../../src/lib/invoices-api";

describe("invoice list display", () => {
  it("returns every confirmed invoice without match-state filters", () => {
    // AI 编辑注释：Artifacts > Invoices 现在只承接已确认的凭证清单。
    // 单张凭证不直接和银行流水匹配，筛选不能再使用 Matched/Unmatched 语义；
    // 页面应展示完整归档列表，具体审批/对账状态回到审批单和流水页面表达。
    const invoices = [
      buildInvoiceListRecord({ id: "inv_confirmed" }),
      buildInvoiceListRecord({ id: "inv_warn", verification_status: "WARN" }),
    ];

    const viewModel = getInvoiceListViewModel({
      invoices,
      locale: "en-US",
      t: createTranslator("en-US", "artifacts.invoices"),
    });

    expect(viewModel.items.map((item) => item.id)).toEqual(["inv_confirmed", "inv_warn"]);
    expect(viewModel.items.map((item) => item.statusLabel)).toEqual(["Confirmed", "Confirmed with warnings"]);
    expect(viewModel.items.map((item) => item.statusDescription)).toEqual([
      "Confirmed inside approval evidence",
      "Confirmed with OCR warnings retained for review",
    ]);
  });
});

describe("invoice detail display", () => {
  it("shows confirmed voucher facts in finance review order", () => {
    // AI 编辑注释：详情页的 Extracted information 是用户核对正式凭证的入口。
    // 欧洲通用口径下，发票号和供应商税号必须分开展示；
    // 这个用例防止后续又把 invoice_number 塞回 Tax ID，导致德国/拉脱维亚等票据被法国化误读。
    const detail = {
      category_label: "Office supplies (606)",
      confirmed_fields: {
        amount_ht: 100,
        amount_ttc: 120.5,
        currency: "EUR",
        document_type: "facture",
        due_date: "2026-05-18",
        invoice_number: "CONF-2026-88",
        invoice_date: "2026-04-18",
        supplier_name: "Acme Paris",
        supplier_siren: "12345678901234",
        supplier_tva_no: "FRAB123456789",
        tva_amount: 20.5,
        tva_rate: 20,
      },
      invoice: buildInvoiceListRecord({
        invoice_amount_minor: 12050,
        invoice_date: "2026-04-18",
        invoice_number: "INV-DEMO",
        supplier_name: "Invoice Supplier",
      }),
      line_items: [],
      matched_transaction: null,
    } satisfies InvoiceDetailRecord;

    const viewModel = getInvoiceDetailViewModel({
      detail,
      locale: "en-US",
      t: createTranslator("en-US", "artifacts.invoices"),
    });

    expect(viewModel.summaryRows).toEqual([
      { label: "Invoice / document no.", value: "CONF-2026-88", valueWrap: "wrap" },
      { label: "Supplier VAT / Tax ID", value: "FRAB123456789", valueWrap: "wrap" },
      { emphasis: "strong", label: "Amount incl. tax", value: "€120.50", valueWrap: "nowrap" },
      { label: "Amount excl. tax", value: "€100.00", valueWrap: "nowrap" },
      { label: "Tax amount", value: "€20.50", valueWrap: "nowrap" },
      { label: "Date", value: "2026-04-18", valueWrap: "nowrap" },
      { label: "Category", value: "Office supplies (606)", valueWrap: "wrap" },
      { label: "Supplier / merchant", layout: "full-width", value: "Acme Paris", valueWrap: "wrap" },
    ]);
  });

  it("formats line item unit, tax rate, and amount values from API fields", () => {
    // AI 编辑注释：详情页的行项目表只消费后端已经归一化好的 `*_minor` 金额字段。
    // 这里锁定当前 Galeries Lafayette 这类真实凭证明细会把单价/金额都格式化出来，
    // 同时保留每行税率，避免多税率欧洲发票在详情页被压成一条发票级税额。
    const detail = {
      category_label: null,
      confirmed_fields: null,
      invoice: buildInvoiceListRecord({
        currency: "EUR",
        supplier_name: "Galeries Lafayette",
      }),
      line_items: [
        {
          amount_minor: 350000,
          description: "MONTRE OMEGA",
          quantity: 1,
          tva_rate: 21,
          unit_price_minor: 350000,
        },
      ],
      matched_transaction: null,
    } satisfies InvoiceDetailRecord;

    const viewModel = getInvoiceDetailViewModel({
      detail,
      locale: "en-US",
      t: createTranslator("en-US", "artifacts.invoices"),
    });

    expect(viewModel.lineItems).toEqual([
      {
        amount: "€3,500.00",
        description: "MONTRE OMEGA",
        quantity: "1",
        taxRate: "21%",
        unit: "€3,500.00",
      },
    ]);
  });

  it("uses the source file upload time as the header subtitle when OCR names are missing", () => {
    const uploadedAt = "2026-04-18T10:15:00Z";
    const detail = {
      category_label: null,
      confirmed_fields: null,
      invoice: {
        confirmation_status: "pending",
        currency: "EUR",
        id: "inv_demo",
        invoice_amount_minor: null,
        invoice_date: null,
        invoice_number: null,
        invoice_status: "pending",
        match_state: "pending",
        ocr_confidence: null,
        source_file: {
          created_at: uploadedAt,
          download_url: "/source-files/file_demo/download",
          file_name: "95c51f7e-2c1d-4588-8916-0fc4c7921e40.pdf",
          id: "file_demo",
          mime_type: "application/pdf",
          preview_url: null,
        },
        source_file_id: "file_demo",
        suggested_pcg_code: null,
        supplier_name: null,
        verification_status: "PASS",
      },
      line_items: [],
      matched_transaction: null,
    } satisfies InvoiceDetailRecord;

    const viewModel = getInvoiceDetailViewModel({
      detail,
      locale: "en-US",
      t: createTranslator("en-US", "artifacts.invoices"),
    });

    const formattedUploadTime = new Intl.DateTimeFormat("en-US", {
      dateStyle: "medium",
      timeStyle: "short",
    }).format(new Date(uploadedAt));

    expect(viewModel.supplierName).toBe("95c51f7e-2c1d-4588-8916-0fc4c7921e40.pdf");
    expect(viewModel.headerMeta).toBe(`Uploaded ${formattedUploadTime}`);
  });
});

function buildInvoiceListRecord(overrides: Partial<InvoiceListRecord>): InvoiceListRecord {
  return {
    confirmation_status: "confirmed",
    currency: "EUR",
    id: "inv_demo",
    invoice_amount_minor: 12050,
    invoice_date: "2026-04-18",
    invoice_number: "INV-DEMO",
    invoice_status: "confirmed",
    match_state: "unmatched",
    ocr_confidence: 0.92,
    source_file: {
      created_at: "2026-04-18T10:15:00Z",
      download_url: "/source-files/file_demo/download",
      file_name: "invoice.pdf",
      id: "file_demo",
      mime_type: "application/pdf",
      preview_url: null,
    },
    source_file_id: "file_demo",
    suggested_pcg_code: null,
    supplier_name: "Demo Supplier",
    verification_status: "PASS",
    ...overrides,
  };
}
