import type { MainChatApprovalSubmitEvidenceRow } from "@/lib/main-chat-approval-submit-card";
import type { InvoiceCheckerReasonMessages } from "@/i18n/messages/invoice-checker-reason";
import {
  buildInvoiceCheckerReasonTexts,
  formatInvoiceCheckerReasonForSurface,
} from "@/lib/invoice-checker-reason-text";

const PROCESSING_EVIDENCE_STATE_REASON_CODES = new Set(["ocr_evidence_missing_ocr_result"]);

export type MainChatApprovalEvidenceReviewFieldKey =
  | "amount_ttc"
  | "category_id"
  | "currency"
  | "invoice_date"
  | "invoice_number"
  | "pcg_account"
  | "supplier_name";
export type MainChatApprovalEvidenceReviewDraft = Record<
  MainChatApprovalEvidenceReviewFieldKey,
  string
>;
export type MainChatApprovalEvidenceReviewReasonKey =
  | "missingAmount"
  | "missingCurrency"
  | "missingInvoiceDate"
  | "missingSupplier"
  | "reviewRequired";

export type MainChatApprovalEvidenceReviewReasonCopy = {
  evidenceReviewReasonLabels: Record<MainChatApprovalEvidenceReviewReasonKey, string>;
  invoiceCheckerReason: InvoiceCheckerReasonMessages;
};

export function buildReviewEvidenceDraft(
  row: MainChatApprovalSubmitEvidenceRow | null,
): MainChatApprovalEvidenceReviewDraft {
  return {
    amount_ttc: row?.amountTtc != null ? String(row.amountTtc) : "",
    // AI 编辑注释：Review 弹窗里的分类字段只回写审批草稿建议元数据。
    // 它优先取后端 canonical category/PCG 字段，兼容 suggested 别名，但不做本地推断。
    category_id: row?.categoryId ?? row?.suggestedCategoryId ?? "",
    currency: row?.currency ?? "",
    invoice_date: row?.dateLabel ?? "",
    invoice_number: row?.invoiceNumber ?? "",
    pcg_account: row?.pcgAccount ?? row?.suggestedPcgCode ?? "",
    supplier_name: row?.merchantName ?? "",
  };
}

export function buildReviewEvidencePayload(
  draft: MainChatApprovalEvidenceReviewDraft,
): Record<string, unknown> {
  const payload: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(draft)) {
    const trimmed = value.trim();
    if (!trimmed) {
      continue;
    }
    // AI 编辑注释：金额字段后端按主币单位接收，审批单主金额再由后端换算成 minor。
    // 前端只做输入字符串到 number 的轻量转换，不在本地重算审批金额或判断可信度。
    if (key === "amount_ttc") {
      const amount = Number(trimmed);
      if (Number.isFinite(amount) && amount > 0) {
        payload[key] = amount;
      }
      continue;
    }
    payload[key] = key === "currency" ? trimmed.toUpperCase() : trimmed;
  }
  return payload;
}

export function buildEvidenceReviewReasons(
  copy: MainChatApprovalEvidenceReviewReasonCopy,
  row: MainChatApprovalSubmitEvidenceRow,
  draft?: MainChatApprovalEvidenceReviewDraft,
) {
  const reasons = buildInvoiceCheckerReasonTexts(copy.invoiceCheckerReason, row.riskReasons).map(
    formatInvoiceCheckerReasonForSurface,
  );
  // AI 编辑注释：Review 弹窗打开后，用户正在编辑的草稿值就是当前 UI 真相源；
  // 原始 OCR row 只用于初始化。原因列表必须随草稿字段变化，否则字段已经补齐时
  // 仍会显示“需要人工核实”的兜底文案，误导用户认为 checker 还没通过。
  const amountText = draft?.amount_ttc.trim();
  const amountValue = amountText ? Number(amountText) : row.amountTtc;
  const currency = draft?.currency.trim() || row.currency;
  const invoiceDate = draft?.invoice_date.trim() || row.dateLabel;
  const supplierName = draft?.supplier_name.trim() || row.merchantName;
  if (amountValue == null || !Number.isFinite(Number(amountValue)) || Number(amountValue) <= 0) {
    reasons.push(copy.evidenceReviewReasonLabels.missingAmount);
  }
  if (!currency) {
    reasons.push(copy.evidenceReviewReasonLabels.missingCurrency);
  }
  if (!invoiceDate) {
    reasons.push(copy.evidenceReviewReasonLabels.missingInvoiceDate);
  }
  if (!supplierName) {
    reasons.push(copy.evidenceReviewReasonLabels.missingSupplier);
  }
  // AI 编辑注释：checker reason 与字段缺口在同一处去重返回，Review 弹窗和
  // 主卡片凭证行都消费这个结果，避免一个 surface 显示 FAIL 原因而另一个仍显示 Pending。
  return Array.from(new Set(reasons));
}

export function buildEvidenceDisplayRiskReasons(
  copy: MainChatApprovalEvidenceReviewReasonCopy,
  row: MainChatApprovalSubmitEvidenceRow,
): string[] {
  const checkerReasonTexts = buildInvoiceCheckerReasonTexts(
    copy.invoiceCheckerReason,
    row.riskReasons,
  ).map(formatInvoiceCheckerReasonForSurface);
  if (checkerReasonTexts.length > 0) {
    return checkerReasonTexts;
  }
  if (row.status !== "processing" && row.status !== "pending") {
    return row.riskReasons;
  }
  // AI 编辑注释：处理中凭证的 missing OCR result 是状态码，不是用户要核实的
  // 风险文案；统一 helper 在 Main Chat OCR 结果行和 Review 入口之间保持同一过滤口径。
  return row.riskReasons.filter((reason) => !PROCESSING_EVIDENCE_STATE_REASON_CODES.has(reason));
}
