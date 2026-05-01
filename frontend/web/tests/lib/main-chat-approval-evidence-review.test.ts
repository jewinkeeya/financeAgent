import { describe, expect, it } from "vitest";

import {
  buildEvidenceReviewReasons,
  buildReviewEvidenceDraft,
  buildReviewEvidencePayload,
  type MainChatApprovalEvidenceReviewDraft,
  type MainChatApprovalEvidenceReviewReasonCopy,
} from "../../src/lib/main-chat-approval-evidence-review";
import { invoiceCheckerReasonMessagesEn } from "../../src/i18n/messages/invoice-checker-reason";
import type { MainChatApprovalSubmitEvidenceRow } from "../../src/lib/main-chat-approval-submit-card";

const COPY: MainChatApprovalEvidenceReviewReasonCopy = {
  evidenceReviewReasonLabels: {
    missingAmount: "缺少金额",
    missingCurrency: "缺少币种",
    missingInvoiceDate: "缺少发票日期",
    missingSupplier: "缺少商户 / 供应商",
    reviewRequired: "OCR 结果需要人工核实",
  },
  invoiceCheckerReason: invoiceCheckerReasonMessagesEn,
};

function buildReviewRow(
  overrides: Partial<MainChatApprovalSubmitEvidenceRow> = {},
): MainChatApprovalSubmitEvidenceRow {
  return {
    allowedActions: [],
    extractedFields: [],
    id: "file_invoice_review_1",
    riskReasons: ["ocr_evidence_failed"],
    sourceName: "file_invoice_review_1",
    status: "needs_review",
    statusLabel: null,
    ...overrides,
  };
}

describe("main chat approval evidence review helpers", () => {
  it("uses the current review draft to clear field-gap reasons while the dialog is open", () => {
    const draft: MainChatApprovalEvidenceReviewDraft = {
      amount_ttc: "12",
      category_id: "",
      currency: "USD",
      invoice_date: "2020-09-01",
      invoice_number: "",
      pcg_account: "",
      supplier_name: "redo",
    };

    expect(buildEvidenceReviewReasons(COPY, buildReviewRow(), draft)).toEqual([]);
  });

  it("shows checker reason and suggested action while suppressing internal OCR state codes", () => {
    const row = buildReviewRow({
      amountTtc: 12,
      currency: "EUR",
      dateLabel: "2026-04-26",
      merchantName: "ACME SAS",
      riskReasons: ["AMOUNT_INCONSISTENCY_FAIL", "ocr_evidence_failed"],
    });

    expect(buildEvidenceReviewReasons(COPY, row)).toEqual([
      "The voucher amounts do not reconcile. - Review the voucher manually.",
    ]);
  });

  it("keeps category metadata in the editable review draft and submit payload", () => {
    const draft = buildReviewEvidenceDraft(
      buildReviewRow({
        categoryId: "telecom_internet",
        pcgAccount: "626",
      }),
    );

    expect(draft.category_id).toBe("telecom_internet");
    expect(draft.pcg_account).toBe("626");
    expect(buildReviewEvidencePayload(draft)).toMatchObject({
      category_id: "telecom_internet",
      pcg_account: "626",
    });
  });
});
