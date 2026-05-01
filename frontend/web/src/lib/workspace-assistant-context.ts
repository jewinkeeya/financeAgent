import type {
  ApprovalTicketDetailResponseContract,
  ReportArtifactContract,
} from "@keeya/contracts";
import type { LocaleCode } from "@/i18n/locales";
import type { InvoiceDetailViewModel } from "@/lib/invoices-display";
import type { InvoiceDetailRecord } from "@/lib/invoices-api";
import type { TaskInboxItem } from "@/lib/tasks-api";
import type { TransactionDetailSnapshot } from "@/lib/transactions-api";

export type WorkspaceAssistantArtifactType =
  | "approval_ticket"
  | "invoice"
  | "report"
  | "task"
  | "transaction";

export type WorkspaceAssistantModuleHint =
  | "approval"
  | "general"
  | "ocr"
  | "reconciliation"
  | "reporting";

type WorkspaceAssistantContextValue = boolean | number | string | null;

type WorkspaceAssistantContextRecord = Record<string, WorkspaceAssistantContextValue>;

export type WorkspaceAssistantLinkedRef = {
  label?: string | null;
  ref_id: string;
  ref_type: string;
};

export type WorkspaceAssistantArtifactContext = {
  artifact_id: string;
  artifact_type: WorkspaceAssistantArtifactType;
  context_id: string;
  display_name: string;
  line_items?: Array<{
    amount: string;
    description: string;
    quantity: string;
    tax_rate: string;
  }>;
  linked_refs?: WorkspaceAssistantLinkedRef[];
  module_hint: WorkspaceAssistantModuleHint;
  source_file_id?: string | null;
  status: WorkspaceAssistantContextRecord;
  summary: WorkspaceAssistantContextRecord;
};

export function buildInvoiceWorkspaceArtifactContext({
  detail,
  detailView,
}: {
  detail: InvoiceDetailRecord;
  detailView: InvoiceDetailViewModel;
}): WorkspaceAssistantArtifactContext {
  const invoice = detail.invoice;
  const confirmedFields = detail.confirmed_fields;
  const category =
    detail.category_label
    ?? readFirstString(
      invoice.suggested_pcg_code,
      confirmedFields?.suggested_pcg_code,
      confirmedFields?.pcg_account,
      confirmedFields?.category_id,
      confirmedFields?.suggested_category_id,
    );
  const amountIncludingTax = readStrongSummaryValue(detailView) ?? "";
  const supplierName = readFirstString(confirmedFields?.supplier_name, invoice.supplier_name);

  // AI 编辑注释：右侧助手只需要当前业务对象的“可解释上下文”，不能拿到原件下载地址、
  // preview URL、deeplink 或浏览器本地路径。这里从 detail/detailView 中挑选已在页面可见、
  // 且不会被前端当作正式财务真相写回的数据，供后端 prompt runtime 解释 OCR/分类边界。
  return {
    artifact_id: invoice.id,
    artifact_type: "invoice",
    context_id: `invoice:${invoice.id}`,
    display_name: detailView.supplierName,
    line_items: detailView.lineItems.slice(0, 5).map((lineItem) => ({
      amount: lineItem.amount,
      description: lineItem.description,
      quantity: lineItem.quantity,
      tax_rate: lineItem.taxRate,
    })),
    module_hint: "ocr",
    source_file_id: invoice.source_file_id,
    status: {
      category_state: category == null ? "missing" : "present",
      confirmation_status: invoice.confirmation_status,
      invoice_status: invoice.invoice_status,
      match_state: invoice.match_state,
      verification_status: invoice.verification_status,
    },
    summary: {
      amount_including_tax: amountIncludingTax,
      category,
      category_display: category ?? "—",
      invoice_date: readFirstString(confirmedFields?.invoice_date, invoice.invoice_date),
      invoice_number: readFirstString(confirmedFields?.invoice_number, invoice.invoice_number),
      supplier_name: supplierName,
    },
  };
}

export function buildTransactionWorkspaceArtifactContext({
  locale,
  snapshot,
}: {
  locale: LocaleCode;
  snapshot: TransactionDetailSnapshot;
}): WorkspaceAssistantArtifactContext {
  const transaction = snapshot.transaction;
  const linkedRefs = compactLinkedRefs([
    {
      ref_id: snapshot.approval_ticket_id ?? transaction.approval_ticket_id,
      ref_type: "approval_ticket",
    },
    {
      label: readFirstString(snapshot.linked_invoice?.invoice_number, snapshot.linked_invoice?.supplier_name),
      ref_id: snapshot.linked_invoice?.id,
      ref_type: "invoice",
    },
  ]);

  // AI 编辑注释：流水详情上下文必须把“银行事实、分类状态、对账引用”一起交给助手，
  // 否则用户在右侧追问分类/匹配原因时，模型只看到聊天文本会误以为缺少 period。
  // 这里仍只传展示摘要和对象引用，不传可写草稿、权限或 allocation 明细。
  return {
    artifact_id: transaction.id,
    artifact_type: "transaction",
    context_id: `transaction:${transaction.id}`,
    display_name:
      readFirstString(transaction.bank_reference, transaction.counterparty_name, transaction.description)
      ?? transaction.id,
    linked_refs: linkedRefs,
    module_hint: "reconciliation",
    status: {
      allocation_status: transaction.allocation_status ?? null,
      classification_status: transaction.classification_status ?? null,
      match_status: transaction.match_status ?? null,
      reconciliation_status: transaction.reconciliation_status,
    },
    summary: {
      amount: formatMinorCurrency(transaction.amount_minor, transaction.currency, locale),
      bank_reference: transaction.bank_reference ?? null,
      booked_at: transaction.booked_at,
      counterparty_name: transaction.counterparty_name ?? null,
      description: transaction.description ?? null,
      pcg_code: transaction.pcg_code ?? null,
    },
  };
}

export function buildReportWorkspaceArtifactContext({
  artifact,
}: {
  artifact: ReportArtifactContract;
}): WorkspaceAssistantArtifactContext {
  const linkedRefs = compactLinkedRefs(
    artifact.trace_refs.slice(0, 8).map((traceRef) => ({
      label: traceRef.label ?? null,
      ref_id: traceRef.ref_id,
      ref_type: traceRef.ref_type,
    })),
  );

  // AI 编辑注释：报表详情上下文只传 artifact 的生成快照摘要和 trace 引用。
  // export download_url、storage_key、checksum 等文件定位信息不进入 assistant context，
  // 避免模型把下载凭据或存储路径当成可解释的业务事实。
  return {
    artifact_id: artifact.id,
    artifact_type: "report",
    context_id: `report:${artifact.id}`,
    display_name: `${artifact.report_type} ${artifact.period_key}`.trim(),
    linked_refs: linkedRefs,
    module_hint: "reporting",
    status: {
      error_count: artifact.errors.length,
      export_count: artifact.exports.length,
      is_finalized: artifact.is_finalized,
      strict_mode: artifact.strict_mode,
      verification_status: artifact.verification_status,
      warning_count: artifact.warnings.length,
    },
    summary: {
      period_from: artifact.period_from,
      period_key: artifact.period_key,
      period_to: artifact.period_to,
      report_family: artifact.report_family,
      report_type: artifact.report_type,
      source_mode: artifact.source_mode,
      template_used: artifact.template_used,
      version_no: artifact.version_no,
    },
  };
}

export function buildApprovalWorkspaceArtifactContext({
  detail,
  locale,
}: {
  detail: ApprovalTicketDetailResponseContract;
  locale: LocaleCode;
}): WorkspaceAssistantArtifactContext {
  const ticket = detail.ticket;
  const linkedRefs = compactLinkedRefs([
    {
      ref_id: ticket.matched_transaction_id,
      ref_type: "transaction",
    },
    ...readApprovalEvidenceSourceFileIds(ticket).map((sourceFileId) => ({
      ref_id: sourceFileId,
      ref_type: "source_file",
    })),
  ]);

  // AI 编辑注释：审批单上下文把当前节点、状态机位置、金额和证据引用交给助手。
  // 它不能携带用户正在输入的 comment/draft，也不能替代后端审批状态机做动作权限判断。
  return {
    artifact_id: ticket.id,
    artifact_type: "approval_ticket",
    context_id: `approval_ticket:${ticket.id}`,
    display_name: `${ticket.ticket_type} ${ticket.id}`,
    linked_refs: linkedRefs,
    module_hint: "approval",
    source_file_id: ticket.source_doc_id,
    status: {
      current_node: ticket.current_node ?? null,
      reconciliation_status: ticket.reconciliation_status ?? null,
      rule_hit_count: detail.rule_hits.length,
      status: ticket.status,
      ticket_version: ticket.ticket_version,
    },
    summary: {
      amount: formatMinorCurrency(ticket.amount_minor, ticket.currency, locale),
      counterparty_name: ticket.counterparty_name ?? null,
      currency: ticket.currency,
      due_date: ticket.due_date ?? null,
      expected_date: ticket.expected_date ?? null,
      source_channel: ticket.source_channel,
      ticket_type: ticket.ticket_type,
    },
  };
}

export function buildTaskWorkspaceArtifactContext({
  item,
}: {
  item: TaskInboxItem;
}): WorkspaceAssistantArtifactContext {
  const linkedRefs = compactLinkedRefs([
    {
      label: item.business_title,
      ref_id: item.business_ref_id,
      ref_type: item.business_ref_type,
    },
    {
      ref_id: item.job_id,
      ref_type: "job",
    },
    {
      ref_id: item.work_item_id,
      ref_type: "work_item",
    },
  ]);

  // AI 编辑注释：任务详情的 action_token、deeplink_url 和 latest_deeplink_url 都是执行/导航材料，
  // 不能塞进 LLM 上下文。助手只需要知道当前任务为什么阻塞、对应哪个业务对象，
  // 真正的确认或重试仍必须走后端 action token 接口。
  return {
    artifact_id: item.item_id,
    artifact_type: "task",
    context_id: `task:${item.item_id}`,
    display_name: item.business_title ?? item.display_summary ?? item.item_id,
    linked_refs: linkedRefs,
    module_hint: inferTaskModuleHint(item),
    source_file_id: item.source_file_id,
    status: {
      action_state: item.action_state,
      is_latest_message: item.is_latest_message,
      job_state: item.job_state,
      message_status: item.message_status,
      verification_status: item.verification_status,
      work_item_state: item.work_item_state ?? null,
    },
    summary: {
      business_ref_id: item.business_ref_id,
      business_ref_type: item.business_ref_type,
      display_summary: item.display_summary,
      job_type: item.job_type,
      next_action: item.next_action ?? null,
      reason_code: item.reason_code ?? null,
      recommended_action: item.recommended_action ?? null,
    },
  };
}

function readStrongSummaryValue(detailView: InvoiceDetailViewModel) {
  return detailView.summaryRows.find((row) => row.emphasis === "strong")?.value ?? null;
}

function readFirstString(...values: Array<null | string | undefined>) {
  for (const value of values) {
    if (typeof value === "string" && value.trim() !== "") {
      return value;
    }
  }

  return null;
}

function formatMinorCurrency(
  amountMinor: null | number | undefined,
  currency: null | string | undefined,
  locale: LocaleCode,
) {
  if (typeof amountMinor !== "number") {
    return null;
  }

  const normalizedCurrency = readFirstString(currency) ?? "EUR";
  try {
    return new Intl.NumberFormat(locale, {
      currency: normalizedCurrency,
      style: "currency",
    }).format(amountMinor / 100);
  } catch {
    return `${normalizedCurrency} ${(amountMinor / 100).toFixed(2)}`;
  }
}

function compactLinkedRefs(
  candidates: Array<{
    label?: null | string;
    ref_id?: null | string;
    ref_type: string;
  }>,
) {
  const seen = new Set<string>();
  const refs: WorkspaceAssistantLinkedRef[] = [];

  for (const candidate of candidates) {
    const refId = readFirstString(candidate.ref_id);
    if (!refId) {
      continue;
    }
    const dedupeKey = `${candidate.ref_type}:${refId}`;
    if (seen.has(dedupeKey)) {
      continue;
    }
    seen.add(dedupeKey);

    const label = readFirstString(candidate.label);
    refs.push({
      ...(label ? { label } : {}),
      ref_id: refId,
      ref_type: candidate.ref_type,
    });
  }

  return refs;
}

function readApprovalEvidenceSourceFileIds(
  ticket: ApprovalTicketDetailResponseContract["ticket"],
) {
  const sourceFileIds = new Set<string>();
  for (const sourceFileId of ticket.evidence_source_file_ids ?? []) {
    if (sourceFileId.trim()) {
      sourceFileIds.add(sourceFileId.trim());
    }
  }
  const sourceDocId = readFirstString(ticket.source_doc_id);
  if (sourceDocId) {
    sourceFileIds.add(sourceDocId);
  }
  return [...sourceFileIds];
}

function inferTaskModuleHint(item: TaskInboxItem): WorkspaceAssistantModuleHint {
  const rawScope = [
    item.business_ref_type,
    item.job_type,
    item.next_action,
    item.reason_code,
  ]
    .filter((value): value is string => Boolean(value))
    .join(" ")
    .toLowerCase();

  if (rawScope.includes("approval")) {
    return "approval";
  }
  // 中文注释：公开版没有 forecast 模块。旧任务或测试数据如果仍带 forecast 词，
  // 统一降级到 general，避免前端把已裁剪的测算能力重新传给助手上下文。
  if (rawScope.includes("forecast")) {
    return "general";
  }
  if (rawScope.includes("report")) {
    return "reporting";
  }
  if (rawScope.includes("reconciliation") || rawScope.includes("classification")) {
    return "reconciliation";
  }
  if (rawScope.includes("ocr") || rawScope.includes("invoice") || rawScope.includes("source_file")) {
    return "ocr";
  }
  return "general";
}
