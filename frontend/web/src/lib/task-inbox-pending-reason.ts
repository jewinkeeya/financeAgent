import type { InvoiceCheckerReasonMessages } from "@/i18n/messages/invoice-checker-reason";
import {
  buildInvoiceCheckerReasonText,
  formatInvoiceCheckerReasonForSurface,
} from "@/lib/invoice-checker-reason-text";
import type { TaskInboxItem } from "@/lib/task-inbox-types";

const OCR_EVIDENCE_INTERNAL_REASON_PREFIX = "ocr_evidence_";

export function buildTaskInboxPendingReasonText(
  item: TaskInboxItem,
  messages: InvoiceCheckerReasonMessages | null | undefined,
): string | null {
  if (!messages || item.job_type !== "invoice_ocr" || !item.reason_code) {
    return null;
  }
  if (item.reason_code.startsWith(OCR_EVIDENCE_INTERNAL_REASON_PREFIX)) {
    // AI 编辑注释：`ocr_evidence_*` 是审批 evidence 行内部状态，不是 invoice checker
    // catalog 的用户原因。Pending 列表遇到这类状态码时保持后端 summary，不生成
    // 通用“未知 OCR 问题”文案，避免把处理中/旧状态误说成 FAIL。
    return null;
  }

  // AI 编辑注释：Pending list 只在 invoice OCR checker 场景消费新 reason catalog。
  // 其他 verifier/task reason_code 继续走原有结构化详情，避免本任务把银行流水或
  // 通用任务 reason 误映射成凭证 OCR 文案。
  return formatInvoiceCheckerReasonForSurface(
    buildInvoiceCheckerReasonText(messages, item.reason_code),
  );
}
