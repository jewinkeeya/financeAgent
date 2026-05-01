import type {
  InvoiceCheckerReasonCategory,
  InvoiceCheckerReasonMessages,
  InvoiceCheckerSeverity,
  InvoiceCheckerSuggestedActionKey,
} from "@/i18n/messages/invoice-checker-reason";

const OCR_EVIDENCE_INTERNAL_REASON_PREFIX = "ocr_evidence_";
const INVOICE_CHECKER_REASON_CODE_PATTERN = /^[A-Za-z][A-Za-z0-9_]*$/;

export type InvoiceCheckerReasonText = {
  category: InvoiceCheckerReasonCategory;
  displayText: string;
  reasonCode: string | null;
  severity: InvoiceCheckerSeverity;
  suggestedActionKey: InvoiceCheckerSuggestedActionKey;
  suggestedActionText: string;
};

export function buildInvoiceCheckerReasonText(
  messages: InvoiceCheckerReasonMessages,
  reasonCode: string,
): InvoiceCheckerReasonText {
  const reason = messages.reasons[reasonCode as keyof typeof messages.reasons];
  if (reason) {
    return {
      category: reason.category,
      displayText: reason.displayText,
      reasonCode,
      severity: reason.severity,
      suggestedActionKey: reason.suggestedActionKey,
      suggestedActionText: messages.suggestedActions[reason.suggestedActionKey],
    };
  }

  // AI 编辑注释：未知后端 reason_code 仍要给用户可读兜底文案，
  // 但不能把原始 code 拼进 UI；原始值只留在调用方的 telemetry/数据层。
  const fallback = messages.unknownReason;
  return {
    category: fallback.category,
    displayText: fallback.displayText,
    reasonCode: null,
    severity: fallback.severity,
    suggestedActionKey: fallback.suggestedActionKey,
    suggestedActionText: messages.suggestedActions[fallback.suggestedActionKey],
  };
}

export function buildInvoiceCheckerReasonTexts(
  messages: InvoiceCheckerReasonMessages,
  reasonCodes: readonly string[] | null | undefined,
): InvoiceCheckerReasonText[] {
  const seen = new Set<string>();
  const reasons: InvoiceCheckerReasonText[] = [];

  for (const reasonCode of reasonCodes ?? []) {
    const normalizedReasonCode = reasonCode.trim();
    if (!normalizedReasonCode || normalizedReasonCode.startsWith(OCR_EVIDENCE_INTERNAL_REASON_PREFIX)) {
      continue;
    }
    const isRegisteredReason = Boolean(
      messages.reasons[normalizedReasonCode as keyof typeof messages.reasons],
    );
    if (!isRegisteredReason && !INVOICE_CHECKER_REASON_CODE_PATTERN.test(normalizedReasonCode)) {
      continue;
    }
    // AI 编辑注释：部分上游或历史 provider 可能返回尚未注册的小写技术码。
    // 这类值仍来自结构化 reason_code 字段，应展示统一兜底文案；但自然语言
    // 风险句子包含空格/标点，不应被当成 reason_code 重新解释。
    const dedupeKey = isRegisteredReason ? normalizedReasonCode : "__unknown_invoice_checker_reason__";
    if (seen.has(dedupeKey)) {
      continue;
    }
    seen.add(dedupeKey);
    reasons.push(buildInvoiceCheckerReasonText(messages, normalizedReasonCode));
  }

  return reasons;
}

export function formatInvoiceCheckerReasonForSurface(reason: InvoiceCheckerReasonText): string {
  return `${reason.displayText} - ${reason.suggestedActionText}`;
}
