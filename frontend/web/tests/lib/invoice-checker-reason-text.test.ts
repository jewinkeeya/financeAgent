import { describe, expect, it } from "vitest";

import {
  buildInvoiceCheckerReasonText,
  buildInvoiceCheckerReasonTexts,
  formatInvoiceCheckerReasonForSurface,
} from "../../src/lib/invoice-checker-reason-text";
import { invoiceCheckerReasonMessagesEn } from "../../src/i18n/messages/invoice-checker-reason";

describe("invoice checker reason text", () => {
  it("maps a registered reason code to shared display and suggested action text", () => {
    const reason = buildInvoiceCheckerReasonText(
      invoiceCheckerReasonMessagesEn,
      "AMOUNT_INCONSISTENCY_FAIL",
    );

    expect(reason).toMatchObject({
      category: "amount",
      displayText: "The voucher amounts do not reconcile.",
      reasonCode: "AMOUNT_INCONSISTENCY_FAIL",
      severity: "FAIL",
      suggestedActionText: "Review the voucher manually.",
    });
    expect(formatInvoiceCheckerReasonForSurface(reason)).toBe(
      "The voucher amounts do not reconcile. - Review the voucher manually.",
    );
  });

  it("deduplicates checker reasons, ignores internal OCR state codes, and never exposes unknown raw codes", () => {
    const reasons = buildInvoiceCheckerReasonTexts(invoiceCheckerReasonMessagesEn, [
      "OCR_CORE_FIELDS_INSUFFICIENT",
      "ocr_evidence_failed",
      "OCR_CORE_FIELDS_INSUFFICIENT",
      "BACKEND_REASON_NOT_YET_TRANSLATED",
    ]);

    expect(reasons.map((reason) => formatInvoiceCheckerReasonForSurface(reason))).toEqual([
      "Required voucher fields are missing. - Re-upload the voucher.",
      "The OCR issue is not recognized yet. - Review the voucher manually.",
    ]);
    expect(JSON.stringify(reasons)).not.toContain("BACKEND_REASON_NOT_YET_TRANSLATED");
    expect(JSON.stringify(reasons)).not.toContain("ocr_evidence_failed");
  });

  it("falls back for unregistered raw provider codes without leaking the raw code", () => {
    const reasons = buildInvoiceCheckerReasonTexts(invoiceCheckerReasonMessagesEn, [
      "provider_quota",
      "provider_quota",
    ]);

    expect(reasons.map((reason) => formatInvoiceCheckerReasonForSurface(reason))).toEqual([
      "The OCR issue is not recognized yet. - Review the voucher manually.",
    ]);
    expect(JSON.stringify(reasons)).not.toContain("provider_quota");
  });
});
