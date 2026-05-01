import type { ApprovalTicketDetailResponseContract } from "@keeya/contracts";

import {
  readWorkflowObjectList,
  readWorkflowStringList,
} from "@/lib/approvals-display";
import { buildApprovalDetailHref as buildApprovalRouteHref } from "@/lib/approval-routes";

export type MainChatApprovalTicketType = "customer_collection" | "expense_claim" | "service_purchase_request";

export type MainChatApprovalSubmitCardStatus =
  | "draft"
  | "forbidden"
  | "ocr_failed"
  | "ocr_pending"
  | "ocr_pending_confirmation"
  | "stale"
  | "submitted";

export type MainChatApprovalCanonicalHydrationStatus = "fresh" | "snapshot" | "unavailable";

export type MainChatApprovalSubmitFieldKey =
  | "amount"
  | "applicant"
  | "customer"
  | "expectedPaymentDate"
  | "expenseDate"
  | "paymentAccount"
  | "supplier";

export type MainChatApprovalSubmitField = {
  key: MainChatApprovalSubmitFieldKey;
  value: string;
};

export type MainChatApprovalEvidenceStatus =
  | "confirmed"
  | "failed"
  | "hint"
  | "needs_review"
  | "pending"
  | "processing"
  | "recognized"
  | "unknown";

export type MainChatApprovalSubmitEvidenceRow = {
  allowedActions: string[];
  amountDisplay?: string | null;
  amountTtc?: number | null;
  categoryId?: string | null;
  currency?: string | null;
  dateLabel?: string | null;
  documentType?: string | null;
  extractedFields: string[];
  fileName?: string;
  fileType?: string;
  id: string;
  invoiceNumber?: string | null;
  merchantName?: string | null;
  pcgAccount?: string | null;
  riskReasons: string[];
  sourceFileId?: string | null;
  sourceName: string;
  status: MainChatApprovalEvidenceStatus;
  statusLabel: string | null;
  suggestedCategoryId?: string | null;
  suggestedPcgCode?: string | null;
  typeLabel?: string | null;
};

export type MainChatApprovalSubmitAction = {
  method: "POST";
  path: string;
  payload: Record<string, unknown>;
};

export type MainChatApprovalSubmitEntry = {
  approvalCurrentNode: string | null;
  accountStatus: string | null;
  anchorMessageId: string;
  amountInputValue: string | null;
  amountMinor: number | null;
  approvalDetailHref?: string;
  approvalStatus: string | null;
  canonicalHydrationStatus: MainChatApprovalCanonicalHydrationStatus;
  cardStatus: MainChatApprovalSubmitCardStatus;
  currency: string | null;
  description: string;
  duplicateExistingApproval?: boolean;
  evidenceRows: MainChatApprovalSubmitEvidenceRow[];
  missingFields: string[];
  originalCardAnchorMessageId?: string;
  paymentAccount: string | null;
  riskReasons: string[];
  submitAction: MainChatApprovalSubmitAction | null;
  ticketId: string;
  ticketTitle: string;
  ticketType: MainChatApprovalTicketType;
  ticketVersion: number | null;
  topFields: MainChatApprovalSubmitField[];
};

type MainChatApprovalSubmitEntryOptions = {
  anchorMessageId: string | null | undefined;
};

type ObjectRecord = Record<string, unknown>;

const APPROVAL_SUBMIT_REPLY_KINDS = new Set([
  "approval_submit_card",
  "approval_preparation_card",
  "approval_submission_draft",
  "approval_draft",
]);
const APPROVAL_API_PATH_PREFIX = "/api/approvals/";
const LEGACY_APPROVAL_PATH_PREFIX = "/approvals/";
const DESCRIPTION_PAYLOAD_KEYS = ["purpose_description", "description", "purpose"] as const;
const PROCESSING_EVIDENCE_STATE_REASON_CODES = new Set(["ocr_evidence_missing_ocr_result"]);
const OCR_EVIDENCE_INTERNAL_REASON_PREFIX = "ocr_evidence_";
// AI 编辑注释：后端 20260428-03 已把回款审批的 canonical 类型收敛为
// `customer_collection`；前端只把独立版原型名当输入别名归一化，不把它作为新的业务状态。
const SUPPORTED_TICKET_TYPES = new Set([
  "customer_collection",
  "expense_claim",
  "service_purchase_request",
]);
const SERVICE_PURCHASE_SUPPLIER_MISSING_FIELDS = new Set([
  "counterparty_name",
  "supplier_name",
]);
const SUBMITTED_APPROVAL_STATUSES = new Set([
  "approved",
  "closed",
  "pending_department_head",
  "pending_finance",
  "pending_owner",
  "pending_supplemental",
  "rejected",
  "submitted",
]);

export function buildMainChatApprovalSubmitEntry(
  rawResult: unknown,
  options: MainChatApprovalSubmitEntryOptions,
): MainChatApprovalSubmitEntry | null {
  if (!options.anchorMessageId) {
    return null;
  }

  const result = readObject(rawResult);
  const card = findApprovalSubmitCard(result);
  if (!result || !card) {
    return null;
  }

  const ticketType = readTicketType(card.ticket_type ?? card.ticketType);
  const ticketId = readText(card.ticket_id) ?? readText(card.ticketId);
  if (!ticketType || !ticketId) {
    return null;
  }

  const applicantName =
    readText(readObject(card.applicant)?.name) ??
    readText(card.applicant_name) ??
    readText(card.applicantName);
  const amountMinor = readAmountMinor(card.amount, card.amount_minor);
  const currency = readCurrency(card.amount, card.currency);
  const amount = readAmountDisplay(card.amount, amountMinor, currency);
  const amountInputValue = readAmountInputValue(card.amount, amountMinor);
  const expenseDate = readText(card.occurred_at) ?? readText(card.expense_date);
  const expectedPaymentDate =
    readText(card.expected_payment_at) ??
    readText(card.expected_payment_date) ??
    readText(card.expectedDate);
  const supplier = readText(card.supplier_name) ?? readText(card.supplierName);
  // AI 编辑注释：回款卡的客户只来自后端 payload 的客户/交易对手字段。
  // 这里不从聊天正文、文件名或 OCR 原文推断客户，避免 Main Chat 展示层创造财务事实。
  const customer =
    readText(card.customer_name) ??
    readText(card.customerName) ??
    readText(card.counterparty_name) ??
    readText(card.counterpartyName);
  const paymentAccount = readPaymentAccount(card.payment_account);
  const submitActionInput = card.submit_action ?? card.submitAction;
  const rawRiskReasons = dedupeStrings([
    ...readStringList(card.risk_reasons),
    ...readStringList(readObject(submitActionInput)?.blocked_reasons),
    ...readStringList(readObject(submitActionInput)?.blockedReasons),
  ]);
  const missingFields = readStringList(card.missing_fields);
  const rawEvidenceRows = normalizeServicePurchaseSupplierReviewRows({
    evidenceRows: readEvidenceRows(card.evidence_rows ?? card.evidenceRows),
    missingFields,
    supplier,
    ticketType,
  });
  const approvalStatus = readText(card.status);
  const cardStatus = readCardStatus(card, rawEvidenceRows);
  const evidenceRows = normalizeSubmittedEvidenceRows(cardStatus, rawEvidenceRows);
  const riskReasons = normalizeCardRiskReasons(rawRiskReasons, cardStatus);
  const approvalCurrentNode = readText(card.current_node) ?? readText(card.currentNode);
  const submitAction = readSubmitAction(submitActionInput);
  const ticketVersion = readNumber(card.ticket_version) ?? readNumber(card.ticketVersion);

  // AI 编辑注释：Main Chat 只从后端卡片 payload 的白名单字段生成 UI 模型。
  // 这里故意不读取聊天正文、raw OCR、action token 或 payment execution 字段，
  // 防止待提交卡片变成财务事实来源或付款状态来源。
  const entry: MainChatApprovalSubmitEntry = {
    approvalCurrentNode,
    accountStatus: readText(readObject(card.payment_account)?.status) ?? readText(card.account_status),
    anchorMessageId: options.anchorMessageId,
    amountInputValue,
    amountMinor,
    approvalDetailHref: buildApprovalDetailHref(
      readText(card.approval_ticket_id) ?? readText(card.approvalTicketId) ?? ticketId,
    ),
    approvalStatus,
    canonicalHydrationStatus: "snapshot",
    cardStatus,
    currency,
    description: readText(card.purpose_description) ?? readText(card.description) ?? readText(card.purpose) ?? "",
    duplicateExistingApproval:
      readBoolean(card.duplicate_existing_approval) ??
      readBoolean(card.duplicateExistingApproval) ??
      false,
    evidenceRows,
    missingFields,
    originalCardAnchorMessageId: readText(card.original_card_anchor_message_id) ?? readText(card.originalCardAnchorMessageId) ?? undefined,
    paymentAccount,
    riskReasons,
    // AI 编辑注释：submit_action 只对仍处于 draft 的审批草稿有效。
    // 历史消息或后端 replay 可能携带旧的 submit_action；一旦 ticket.status 已经进入
    // pending_department_head / pending_finance / approved 等正式审批状态，
    // 前端必须在入场时丢弃它，避免重复提交。
    // AI 编辑注释：Review 现在是提交前的人工核实动作，不再等同 OCR 阻断。
    // 后端如果已经清空 missing/blocking 并返回 enabled submit_action，卡片即使仍显示
    // Review 风险，也要允许用户提交；处理中和已提交状态仍不能沿用旧动作。
    submitAction: cardStatus === "draft" || cardStatus === "ocr_pending_confirmation"
      ? submitAction
      : null,
    ticketId,
    ticketTitle: readText(card.title) ?? ticketId,
    ticketType,
    ticketVersion,
    topFields: buildTopFields({
      amount,
      applicantName,
      expectedPaymentDate,
      expenseDate,
      customer,
      paymentAccount,
      supplier,
      ticketType,
    }),
  };

  return applyApprovalCardHydration(entry, result);
}

export function shouldRequireMainChatApprovalConfirmation(
  entry: MainChatApprovalSubmitEntry | null,
) {
  return Boolean(entry && (entry.riskReasons.length > 0 || entry.missingFields.length > 0));
}

export function buildApprovalDetailHref(ticketId: string | null, role?: string | null, status?: string | null) {
  return buildApprovalRouteHref(ticketId, role, status);
}

export function withMainChatApprovalCanonicalTicket(
  entry: MainChatApprovalSubmitEntry | null,
  ticket: {
    current_node?: string | null;
    id?: string | null;
    status?: string | null;
    ticket_id?: string | null;
    ticket_version?: number | null;
  } | null,
) {
  if (!entry || !ticket) {
    return entry;
  }
  const ticketId = readText(ticket.id) ?? readText(ticket.ticket_id);
  if (ticketId && ticketId !== entry.ticketId) {
    return entry;
  }
  const status = readText(ticket.status);
  const currentNode = readText(ticket.current_node);
  const ticketVersion = readNumber(ticket.ticket_version) ?? entry.ticketVersion;
  // AI 编辑注释：canonical ticket 的 status 与 current_node 语义不同。
  // `status` 表示当前等待哪个角色，`current_node` 表示流程节点；
  // 这里把两者都保留下来，供 Main Chat badge 优先按节点展示。
  const canonicalEntryFields = {
    approvalCurrentNode: currentNode ?? entry.approvalCurrentNode,
    approvalStatus: status ?? entry.approvalStatus,
    ticketVersion,
  };

  if (status && SUBMITTED_APPROVAL_STATUSES.has(status)) {
    // AI 编辑注释：Main Chat 历史消息可能保存的是提交前 draft 卡片。
    // 页面重新进入时以 canonical approval ticket 为准：正式审批状态表示同一单据
    // 已经离开草稿，不允许沿用历史 submit_action 继续提交。
    return {
      ...entry,
      approvalDetailHref: buildApprovalDetailHref(ticketId ?? entry.ticketId),
      ...canonicalEntryFields,
      cardStatus: "submitted" as const,
      evidenceRows: normalizeSubmittedEvidenceRows("submitted", entry.evidenceRows),
      submitAction: null,
    };
  }

  return ticketVersion !== entry.ticketVersion ||
    canonicalEntryFields.approvalCurrentNode !== entry.approvalCurrentNode ||
    canonicalEntryFields.approvalStatus !== entry.approvalStatus
    ? {
        ...entry,
        ...canonicalEntryFields,
        submitAction: withActionTicketVersion(entry.submitAction, ticketVersion),
      }
    : entry;
}

export function withMainChatApprovalCanonicalDetail(
  entry: MainChatApprovalSubmitEntry | null,
  detail: ApprovalTicketDetailResponseContract | null,
) {
  if (!entry || !detail) {
    return entry;
  }

  const ticket = readObject(detail.ticket);
  const ticketId = readText(ticket?.id);
  if (ticketId && ticketId !== entry.ticketId) {
    return entry;
  }

  const canonicalCard = buildCanonicalApprovalSubmitCardFromDetail(entry, detail);
  if (!canonicalCard) {
    return withMainChatApprovalCanonicalTicket(entry, detail.ticket);
  }

  const refreshedEntry = buildMainChatApprovalSubmitEntry(
    {
      approval_submit_card: canonicalCard,
      reply_kind: "approval_submit_card",
    },
    { anchorMessageId: entry.anchorMessageId },
  );

  return preserveDuplicateExistingApprovalNotice(
    entry,
    refreshedEntry ?? withMainChatApprovalCanonicalTicket(entry, detail.ticket),
  );
}

export function shouldPollMainChatApprovalCanonicalDetail(
  entry: MainChatApprovalSubmitEntry | null,
) {
  if (!entry || entry.cardStatus === "submitted") {
    return false;
  }

  /**
   * 中文注释：Main Chat 审批提交卡只在“凭证仍在后端处理中”时继续回源刷新。
   * 已识别、需核实、失败或已提交都属于稳定展示态，不应该让卡片在聊天流里无限轮询。
   */
  return entry.evidenceRows.some((row) => row.status === "processing" || row.status === "pending");
}

export function withMainChatApprovalOriginalCardAnchors(
  entries: readonly MainChatApprovalSubmitEntry[],
) {
  const firstCardAnchorByTicketId = new Map<string, string>();

  return entries.map((entry) => {
    const originalCardAnchorMessageId = firstCardAnchorByTicketId.get(entry.ticketId);
    if (!entry.duplicateExistingApproval && !firstCardAnchorByTicketId.has(entry.ticketId)) {
      firstCardAnchorByTicketId.set(entry.ticketId, entry.anchorMessageId);
    }
    if (!entry.duplicateExistingApproval) {
      return entry.originalCardAnchorMessageId
        ? { ...entry, originalCardAnchorMessageId: undefined }
        : entry;
    }

    // AI 编辑注释：重复上传提示卡只允许定位到当前已加载会话里更早出现的同一审批卡。
    // 如果历史消息未加载、已清理或没有可用 message id，就保持 undefined，
    // 渲染层会隐藏“定位到原审批卡”，避免点击一个无法完成的动作。
    return {
      ...entry,
      originalCardAnchorMessageId:
        originalCardAnchorMessageId ?? entry.originalCardAnchorMessageId,
    };
  });
}

function preserveDuplicateExistingApprovalNotice(
  previousEntry: MainChatApprovalSubmitEntry,
  nextEntry: MainChatApprovalSubmitEntry | null,
) {
  if (!nextEntry || !previousEntry.duplicateExistingApproval) {
    return nextEntry;
  }

  // AI 编辑注释：重复上传提示卡会在渲染后继续回源刷新 canonical approval detail。
  // canonical detail 只知道审批单当前事实，不知道“这条消息是重复上传反馈”；
  // 因此刷新时必须把 duplicate notice 语义和原卡锚点从上一版 entry 带回来，
  // 否则几秒后轻量提示卡会被重建成完整审批表单。
  return {
    ...nextEntry,
    duplicateExistingApproval: true,
    originalCardAnchorMessageId: previousEntry.originalCardAnchorMessageId,
  };
}

export function withMainChatApprovalSubmitDescriptionDraft(
  entry: MainChatApprovalSubmitEntry | null,
  description: string,
) {
  return withMainChatApprovalSubmitDraft(entry, { description });
}

export function withMainChatApprovalSubmitDraft(
  entry: MainChatApprovalSubmitEntry | null,
  draft: {
    amountMinor?: number | null;
    description: string;
  },
) {
  if (!entry) {
    return null;
  }

  // AI 编辑注释：用途说明和金额是 P05-A 当前允许在卡片内编辑的字段。
  // 提交仍沿用后端返回的 submit_action 路径和既有 payload，只把用户当前草稿写入
  // purpose_description / amount_minor，避免前端自行创造审批 endpoint 或覆盖账户、OCR 等可信事实。
  return {
    ...entry,
    description: draft.description,
    submitAction: entry.submitAction
      ? {
          ...entry.submitAction,
          payload: withSubmitPayloadDraft(entry.submitAction.payload, draft),
        }
      : null,
  };
}

function findApprovalSubmitCard(result: ObjectRecord | null) {
  if (!result) {
    return null;
  }

  const hydratedCard = readHydratedApprovalSubmitCard(result);
  if (hydratedCard) {
    return hydratedCard;
  }

  const directCard =
    readObject(result.approval_submit_card) ??
    readObject(result.approvalSubmitCard) ??
    readObject(readObject(result.preview)?.approval_submit_card);
  if (directCard) {
    return directCard;
  }

  const replyKind = readText(result.reply_kind);
  if (replyKind && APPROVAL_SUBMIT_REPLY_KINDS.has(replyKind)) {
    return result;
  }

  return null;
}

function applyApprovalCardHydration(
  entry: MainChatApprovalSubmitEntry,
  result: ObjectRecord,
) {
  const hydration = readApprovalCardHydration(result);
  if (!hydration) {
    return entry;
  }
  if (readText(hydration.status) === "unavailable") {
    // AI 编辑注释：如果后端无法用 ref 读取 canonical approval detail，
    // 历史快照里的 submit_action 就不能继续被信任；此时退成 stale 只允许用户进详情页处理。
    return {
      ...entry,
      canonicalHydrationStatus: "unavailable" as const,
      cardStatus: "stale" as const,
      submitAction: null,
    };
  }

  const liveTicket = readObject(hydration.live_ticket) ?? readObject(hydration.liveTicket);
  if (liveTicket) {
    // AI 编辑注释：后端历史分页只同步回传 approval_tickets 主表的轻量状态。
    // 它足够阻止已提交草稿继续显示可提交动作，但还不是完整 evidence/detail，
    // 因此前端仍保留 snapshot 状态，卡片挂载后再通过去重缓存异步刷新完整详情。
    return withMainChatApprovalCanonicalTicket(entry, liveTicket) ?? entry;
  }

  const liveDetail = readObject(hydration.live_detail) ?? readObject(hydration.liveDetail);
  if (liveDetail) {
    // AI 编辑注释：历史消息里的 approval_submit_card 只是当时的展示快照。
    // 后端 history hydration 返回 canonical approval detail 时，前端复用现有 detail 投影逻辑
    // 覆盖状态、版本、OCR evidence 和 submit_action，避免旧卡片在回放时继续可提交。
    const refreshedEntry =
      withMainChatApprovalCanonicalDetail(
        entry,
        liveDetail as ApprovalTicketDetailResponseContract,
      ) ?? entry;
    return {
      ...refreshedEntry,
      canonicalHydrationStatus: "fresh" as const,
    };
  }

  const liveCard = readHydratedApprovalSubmitCard(result);
  if (!liveCard) {
    return entry;
  }

  const refreshedEntry =
    buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: liveCard,
        reply_kind: "approval_submit_card",
      },
      { anchorMessageId: entry.anchorMessageId },
    ) ?? entry;
  return {
    ...refreshedEntry,
    canonicalHydrationStatus: "fresh" as const,
  };
}

function readHydratedApprovalSubmitCard(result: ObjectRecord | null) {
  const hydration = readApprovalCardHydration(result);
  if (!hydration || readText(hydration.status) === "unavailable") {
    return null;
  }
  return readObject(hydration.live_card) ?? readObject(hydration.liveCard);
}

function readApprovalCardHydration(result: ObjectRecord | null) {
  if (!result) {
    return null;
  }
  return readObject(result.approval_card_hydration) ?? readObject(result.approvalCardHydration);
}

function buildTopFields({
  amount,
  applicantName,
  expectedPaymentDate,
  expenseDate,
  customer,
  paymentAccount,
  supplier,
  ticketType,
}: {
  amount: string | null;
  applicantName: string | null;
  expectedPaymentDate: string | null;
  expenseDate: string | null;
  customer: string | null;
  paymentAccount: string | null;
  supplier: string | null;
  ticketType: MainChatApprovalTicketType;
}) {
  const fields: MainChatApprovalSubmitField[] = [];
  pushField(fields, "applicant", applicantName);
  pushField(fields, "amount", amount);
  // AI 编辑注释：报销提交卡顶部只保留用户需要立即确认的申请人与金额。
  // 费用发生时间和员工收款账户仍可留在后端 payload 中供正式详情页使用，
  // 但 Main Chat 预提交卡不再把它们提升为表单字段，避免卡片过高并混淆确认重点。
  void expectedPaymentDate;
  void expenseDate;
  void paymentAccount;
  // AI 编辑注释：P05-A 要求三类审批卡共用同一提交面，但第三个顶层字段语义不同：
  // 外部服务购买展示供应商，回款展示客户；账户和时间字段继续留给详情页承接。
  if (ticketType === "customer_collection") {
    pushField(fields, "customer", customer);
  } else if (ticketType !== "expense_claim") {
    pushField(fields, "supplier", supplier);
  }
  return fields;
}

function buildCanonicalApprovalSubmitCardFromDetail(
  entry: MainChatApprovalSubmitEntry,
  detail: ApprovalTicketDetailResponseContract,
) {
  const ticket = readObject(detail.ticket);
  const workflowContext = readObject(detail.workflow_context);
  if (!ticket) {
    return null;
  }

  const ticketId = readText(ticket.id) ?? entry.ticketId;
  const ticketVersion = readNumber(ticket.ticket_version) ?? entry.ticketVersion ?? 1;
  const evidenceItems = readWorkflowObjectList(workflowContext, "ocr_evidence_items");
  const missingFields = readWorkflowStringList(workflowContext, "draft_missing_fields");
  const evidenceBlockingCodes = dedupeStrings(
    evidenceItems.flatMap((item) => readStringList(item.blocking_codes)),
  );
  const evidenceWarningCodes = dedupeStrings([
    ...readWorkflowStringList(workflowContext, "ocr_evidence_warnings"),
    ...evidenceItems.flatMap((item) => readStringList(item.warning_codes)),
  ]);
  const submitBlockedReasons = dedupeStrings([...missingFields, ...evidenceBlockingCodes]);
  const shouldExposeSubmitAction =
    readText(ticket.status) === "draft" && typeof ticketVersion === "number";
  const evidenceAmountMinor = readEvidenceAmountMinor(evidenceItems);
  const ticketAmountMinor = readNumber(ticket.amount_minor);
  const canonicalAmountMinor =
    isPositiveInteger(ticketAmountMinor)
      ? ticketAmountMinor
      : evidenceAmountMinor ?? entry.amountMinor ?? 0;

  /**
   * 中文注释：审批详情 API 里的 `workflow_context` 是当前审批对象的 canonical OCR/evidence 快照。
   * 这里把它受控地投影回 Main Chat 提交卡所需的最小展示模型，确保聊天卡片里的
   * `凭证处理结果`、风险提示与提交门禁跟随后端正式状态推进，而不是停留在最初 assistant 消息的旧 payload。
   */
  return {
    amount_minor: canonicalAmountMinor,
    currency: readText(ticket.currency) ?? entry.currency ?? "EUR",
    expected_payment_date: readText(ticket.expected_date),
    missing_fields: missingFields,
    ocr_evidence_consumer_readiness:
      readText(workflowContext?.ocr_evidence_consumer_readiness)
      ?? (evidenceBlockingCodes.length > 0 ? "blocked" : "ready"),
    payment_account: entry.paymentAccount,
    purpose_description: readText(workflowContext?.purpose_description) ?? entry.description,
    risk_reasons: dedupeStrings([...evidenceBlockingCodes, ...evidenceWarningCodes]),
    source_file_id: readText(ticket.source_doc_id),
    status: readText(ticket.status) ?? "draft",
    current_node: readText(ticket.current_node),
    submit_action: shouldExposeSubmitAction
      ? {
          blocked_reasons: submitBlockedReasons,
          enabled: submitBlockedReasons.length === 0,
          ticket_id: ticketId,
          ticket_version: ticketVersion,
          type: "approval.submit_draft",
        }
      : null,
    // AI 编辑注释：canonical detail 只有通用 counterparty_name。
    // 回款刷新回 Main Chat 时要投影为 customer_name，避免重新渲染成供应商字段。
    customer_name: entry.ticketType === "customer_collection" ? readText(ticket.counterparty_name) : undefined,
    supplier_name: entry.ticketType === "customer_collection" ? undefined : readText(ticket.counterparty_name),
    ticket_id: ticketId,
    ticket_type: readText(ticket.ticket_type) ?? entry.ticketType,
    ticket_version: ticketVersion,
    title: entry.ticketTitle,
    evidence_rows:
      evidenceItems.length > 0
        ? evidenceItems
        : entry.evidenceRows.map((row) => ({
            allowed_actions: row.allowedActions,
            amount_display: row.amountDisplay,
            invoice_date: row.dateLabel,
            original_filename: row.fileName,
            risk_reasons: row.riskReasons,
            source_name: row.sourceName,
            status: row.status,
            status_label: row.statusLabel,
            supplier_name: row.merchantName,
            voucher_type: row.typeLabel,
          })),
  };
}

function pushField(
  fields: MainChatApprovalSubmitField[],
  key: MainChatApprovalSubmitFieldKey,
  value: string | null,
) {
  if (value) {
    fields.push({ key, value });
  }
}

function readTicketType(value: unknown): MainChatApprovalTicketType | null {
  const ticketType = readText(value);
  if (ticketType === "expense") {
    return "expense_claim";
  }
  if (ticketType === "external_service_purchase") {
    return "service_purchase_request";
  }
  // AI 编辑注释：独立版 PRD 截图沿用 `collection_followup` 命名，
  // 后端正式审批对象使用 `customer_collection`；这里仅做展示入口归一化。
  if (ticketType === "collection_followup" || ticketType === "collection") {
    return "customer_collection";
  }
  if (ticketType && SUPPORTED_TICKET_TYPES.has(ticketType)) {
    return ticketType as MainChatApprovalTicketType;
  }
  return null;
}

function normalizeServicePurchaseSupplierReviewRows({
  evidenceRows,
  missingFields,
  supplier,
  ticketType,
}: {
  evidenceRows: MainChatApprovalSubmitEvidenceRow[];
  missingFields: string[];
  supplier: string | null;
  ticketType: MainChatApprovalTicketType;
}) {
  if (
    ticketType !== "service_purchase_request"
    || supplier
    || !missingFields.some((field) => SERVICE_PURCHASE_SUPPLIER_MISSING_FIELDS.has(field))
  ) {
    return evidenceRows;
  }

  let patched = false;
  return evidenceRows.map((row) => {
    if (patched || row.merchantName || row.status === "processing" || row.status === "pending") {
      return row;
    }
    patched = true;
    return {
      ...row,
      riskReasons: dedupeStrings([...row.riskReasons, "counterparty_name"]),
      // 外部服务购买的供应商是提交必填项；当 OCR 凭证已 confirmed
      // 但没有供应商名时，不能继续把行渲染成只读“已识别”。这里把同一行转成
      // Review 入口，让申请人补供应商后仍走后端 evidence review 和 draft submit 门禁。
      status: "needs_review" as const,
      statusLabel: null,
    };
  });
}

function readCardStatus(
  card: ObjectRecord,
  evidenceRows: MainChatApprovalSubmitEvidenceRow[],
): MainChatApprovalSubmitCardStatus {
  const actionFailureCode = readText(card.action_failure_code) ?? readText(card.actionFailureCode);
  const taskState = readText(card.task_state) ?? readText(card.taskState);
  const status = readText(card.status);
  const verificationStatus = readText(card.verification_status) ?? readText(card.verificationStatus);
  const readiness =
    readText(card.ocr_evidence_consumer_readiness) ?? readText(card.ocrEvidenceConsumerReadiness);

  if (actionFailureCode === "version_mismatch" || status === "stale" || status === "expired") {
    return "stale";
  }
  if (
    actionFailureCode === "forbidden" ||
    actionFailureCode === "wrong_actor" ||
    status === "forbidden"
  ) {
    return "forbidden";
  }
  if (status && SUBMITTED_APPROVAL_STATUSES.has(status)) {
    return "submitted";
  }
  if (verificationStatus === "FAIL" || status === "failed") {
    return "ocr_failed";
  }
  if (evidenceRows.some((row) => row.status === "failed" || row.status === "hint")) {
    return "ocr_failed";
  }
  if (evidenceRows.some((row) => row.status === "needs_review")) {
    return "ocr_pending_confirmation";
  }
  if (evidenceRows.some((row) => row.status === "processing" || row.status === "pending")) {
    return "ocr_pending";
  }
  if (taskState === "requires_user_action" || status === "action_required") {
    return "ocr_pending_confirmation";
  }
  if (taskState === "queued" || taskState === "running" || status === "pending") {
    return "ocr_pending";
  }
  if (readiness === "blocked") {
    return "ocr_pending_confirmation";
  }
  return "draft";
}

function readEvidenceRows(value: unknown): MainChatApprovalSubmitEvidenceRow[] {
  if (!Array.isArray(value)) {
    return [];
  }

  return value.flatMap((item, index) => {
    const row = readObject(item);
    if (!row) {
      return [];
    }

    const status = readEvidenceStatus(row);
    const rawSourceName =
      readText(row.original_filename) ??
      readText(row.originalFilename) ??
      readText(row.source_name) ??
      readText(row.file_name) ??
      readText(row.sourceName) ??
      readText(row.fileName);
    const sourceName =
      rawSourceName ??
      readText(row.source_file_id) ??
      readText(row.sourceFileId) ??
      `evidence-${index + 1}`;
    const fileName = rawSourceName ?? `凭证 ${index + 1}`;
    const currency = readText(row.currency);
    // AI 编辑注释：回款 evidence 行使用到账语义字段 payment_date / received_amount / customer_name。
    // 这些字段仍然必须来自后端 evidence row；前端只做白名单读取和展示别名，不推导到账事实。
    const amountTtc = readNumber(row.amount_ttc ?? row.amountTtc ?? row.received_amount ?? row.receivedAmount);
    const amountDisplay = readEvidenceAmountDisplay(
      row.amount_display ?? row.amountDisplay,
      row.amount_ttc ?? row.amountTtc ?? row.received_amount ?? row.receivedAmount,
      currency,
    );
    // AI 编辑注释：分类字段只承接后端 evidence row 的建议元数据。
    // 前端不从商户、文件名或聊天文本推导分类，也不把这些字段写成正式分类结果。
    const categoryId =
      readText(row.category_id) ??
      readText(row.categoryId) ??
      readText(row.suggested_category_id) ??
      readText(row.suggestedCategoryId);
    const suggestedCategoryId =
      readText(row.suggested_category_id) ??
      readText(row.suggestedCategoryId) ??
      readText(row.category_id) ??
      readText(row.categoryId);
    const pcgAccount =
      readText(row.pcg_account) ??
      readText(row.pcgAccount) ??
      readText(row.suggested_pcg_code) ??
      readText(row.suggestedPcgCode);
    const suggestedPcgCode =
      readText(row.suggested_pcg_code) ??
      readText(row.suggestedPcgCode) ??
      readText(row.pcg_account) ??
      readText(row.pcgAccount);
    const riskReasons = normalizeEvidenceRiskReasons(dedupeStrings([
      ...readStringList(row.risk_reasons ?? row.riskReasons),
      ...readStringList(row.blocking_codes ?? row.blockingCodes),
      ...readStringList(row.warning_codes ?? row.warningCodes),
    ]), status);

    return [{
      allowedActions: readStringList(row.allowed_actions ?? row.allowedActions),
      amountDisplay,
      amountTtc: typeof amountTtc === "number" ? amountTtc : null,
      categoryId,
      currency,
      dateLabel: readText(row.payment_date) ?? readText(row.paymentDate) ?? readText(row.invoice_date) ?? readText(row.invoiceDate) ?? readText(row.date),
      documentType: readText(row.document_type) ?? readText(row.documentType) ?? readText(row.voucher_type) ?? readText(row.voucherType) ?? readText(row.material_type) ?? readText(row.materialType),
      extractedFields: readEvidenceExtractedFields(row),
      fileName,
      fileType: readEvidenceFileType({
        fileName,
        fileType: row.file_type ?? row.fileType,
        mimeType: row.mime_type ?? row.mimeType,
      }),
      id:
        readText(row.id) ??
        readText(row.source_file_id) ??
        readText(row.sourceFileId) ??
        readText(row.invoice_id) ??
        `evidence-${index}`,
      invoiceNumber: readText(row.invoice_number) ?? readText(row.invoiceNumber) ?? readText(row.contract_number) ?? readText(row.contractNumber) ?? readText(row.bank_reference) ?? readText(row.bankReference),
      merchantName: readText(row.customer_name) ?? readText(row.customerName) ?? readText(row.supplier_name) ?? readText(row.supplierName) ?? readText(row.merchant_name) ?? readText(row.merchantName),
      pcgAccount,
      riskReasons,
      sourceFileId: readText(row.source_file_id) ?? readText(row.sourceFileId),
      sourceName,
      status,
      statusLabel: readText(row.status_label) ?? readText(row.statusLabel),
      suggestedCategoryId,
      suggestedPcgCode,
      typeLabel: readText(row.voucher_type) ?? readText(row.voucherType) ?? readText(row.document_type) ?? readText(row.documentType) ?? readText(row.material_type) ?? readText(row.materialType),
    }];
  });
}

function normalizeCardRiskReasons(
  reasons: string[],
  cardStatus: MainChatApprovalSubmitCardStatus,
): string[] {
  return reasons.filter((reason) => {
    // AI 编辑注释：`ocr_evidence_*` 是凭证行级 Review / processing 状态码。
    // 顶层提交确认框只承接真正的审批风险和缺失项，不能把这类内部 code
    // 原样展示给用户；行级 Review 弹窗仍会读取 evidence row riskReasons。
    if (reason.startsWith(OCR_EVIDENCE_INTERNAL_REASON_PREFIX)) {
      return false;
    }
    if (cardStatus === "ocr_pending") {
      return !PROCESSING_EVIDENCE_STATE_REASON_CODES.has(reason);
    }
    return true;
  });
}

function normalizeEvidenceRiskReasons(
  reasons: string[],
  status: MainChatApprovalEvidenceStatus,
): string[] {
  if (status !== "processing" && status !== "pending") {
    return reasons;
  }
  // AI 编辑注释：`ocr_evidence_missing_ocr_result` 是后端表达“OCR 结果尚未产出”的
  // 状态码，不是用户可处理的风险原因。前端仍用 status/cardStatus 控制禁用和轮询，
  // 但不把内部状态码渲染到凭证行或顶部风险说明里。
  return reasons.filter((reason) => !PROCESSING_EVIDENCE_STATE_REASON_CODES.has(reason));
}

export function normalizeSubmittedEvidenceRows(
  cardStatus: MainChatApprovalSubmitCardStatus,
  evidenceRows: MainChatApprovalSubmitEvidenceRow[],
) {
  if (cardStatus !== "submitted") {
    return evidenceRows;
  }
  // AI 编辑注释：审批单一旦提交成功，Review 行已经作为审批证据随单流转；
  // UI 必须改成只读已识别状态，避免历史 payload 或本地 submitState 继续暴露 Review 动作。
  return evidenceRows.map((row) =>
    row.status === "needs_review"
      ? { ...row, riskReasons: [], status: "recognized" as const, statusLabel: null }
      : row,
  );
}

function readSubmitAction(value: unknown): MainChatApprovalSubmitAction | null {
  const action = readObject(value);
  if (!action) {
    return null;
  }
  const actionType = readText(action?.type);
  if (actionType === "approval.submit_draft") {
    if (action?.enabled === false) {
      return null;
    }
    const ticketId = readText(action.ticket_id) ?? readText(action.ticketId);
    const ticketVersion = readNumber(action.ticket_version) ?? readNumber(action.ticketVersion);
    if (!ticketId || typeof ticketVersion !== "number") {
      return null;
    }
    // AI 编辑注释：02 后端对 Main Chat 返回的是 typed action，不是完整 URL。
    // 这里仅把受控 action type 映射到已存在的草稿提交 API；仍不按 ticket type
    // 猜正式审批接口，也不绕过后端返回的 enabled / version 门禁。
    return {
      method: "POST",
      path: buildApprovalDraftSubmitPath(ticketId),
      payload: { ticket_version: ticketVersion },
    };
  }

  const method = readText(action?.method)?.toUpperCase();
  const path = readText(action?.path);
  const payload = readObject(action?.payload);
  const normalizedPath = normalizeApprovalDraftSubmitPath(path);
  if (method !== "POST" || !normalizedPath || !payload) {
    return null;
  }

  // AI 编辑注释：submit action 只接受后端返回的受控 POST 路径和 payload。
  // 前端不根据 ticket type 拼接口，也不把旧正式 submit 契约猜成草稿提交契约。
  return {
    method: "POST",
    path: normalizedPath,
    payload,
  };
}

function buildApprovalDraftSubmitPath(ticketId: string) {
  return `/api/approvals/drafts/${encodeURIComponent(ticketId)}/submit`;
}

function normalizeApprovalDraftSubmitPath(path: string | null) {
  if (!path) {
    return null;
  }

  const canonicalDraftPath = normalizeApprovalApiPrefix(path).match(
    /^\/api\/approvals\/drafts\/([^/]+)\/submit$/,
  );
  if (canonicalDraftPath) {
    return `/api/approvals/drafts/${canonicalDraftPath[1]}/submit`;
  }

  const legacyDraftPath = path.match(/^\/approvals\/([^/]+)\/submit$/);
  if (legacyDraftPath) {
    // AI 编辑注释：旧 Main Chat metadata 曾持久化 `/approvals/{ticket}/submit`。
    // 该路径在 `/finance-api` 代理后无法命中 FastAPI router；这里只对明确的
    // draft submit 形态做受控升级，不接受其它审批动作路径。
    return `/api/approvals/drafts/${legacyDraftPath[1]}/submit`;
  }

  return null;
}

function normalizeApprovalApiPrefix(path: string) {
  if (path.startsWith(APPROVAL_API_PATH_PREFIX)) {
    return path;
  }
  if (path.startsWith(LEGACY_APPROVAL_PATH_PREFIX)) {
    return `/api${path}`;
  }
  return path;
}

function withSubmitPayloadDraft(
  payload: Record<string, unknown>,
  draft: {
    amountMinor?: number | null;
    description: string;
  },
) {
  const nextPayload: Record<string, unknown> = {
    ...payload,
    purpose_description: draft.description,
  };

  for (const key of DESCRIPTION_PAYLOAD_KEYS) {
    if (Object.prototype.hasOwnProperty.call(payload, key)) {
      nextPayload[key] = draft.description;
    }
  }
  if (isPositiveInteger(draft.amountMinor)) {
    nextPayload.amount_minor = draft.amountMinor;
  }

  return nextPayload;
}

function withActionTicketVersion(
  action: MainChatApprovalSubmitAction | null,
  ticketVersion: number | null,
) {
  if (!action || typeof ticketVersion !== "number") {
    return action;
  }
  return {
    ...action,
    payload: {
      ...action.payload,
      ticket_version: ticketVersion,
    },
  };
}

function readPaymentAccount(value: unknown) {
  const account = readObject(value);
  return readText(account?.label) ?? readText(account?.display) ?? readText(value);
}

function readAmountDisplay(amount: unknown, amountMinor: number | null, currency: string | null) {
  const amountObject = readObject(amount);
  const display = readText(amountObject?.display);
  if (display) {
    return display;
  }

  const currencyCode = currency ?? "EUR";
  return typeof amountMinor === "number" ? `${currencyCode} ${(amountMinor / 100).toFixed(2)}` : null;
}

function readAmountInputValue(amount: unknown, amountMinor: number | null) {
  const amountObject = readObject(amount);
  const inputValue = readText(amountObject?.input_value) ?? readText(amountObject?.inputValue);
  if (inputValue) {
    return inputValue;
  }
  return typeof amountMinor === "number" ? (amountMinor / 100).toFixed(2) : null;
}

function readAmountMinor(amount: unknown, amountMinor: unknown) {
  const amountObject = readObject(amount);
  const minor = readNumber(amountObject?.minor) ?? readNumber(amountMinor);
  return isPositiveInteger(minor) ? minor : null;
}

function readEvidenceAmountMinor(evidenceItems: ObjectRecord[]) {
  for (const item of evidenceItems) {
    const evidenceStatus = readText(item.evidence_status);
    if (evidenceStatus !== "confirmed" && evidenceStatus !== "reviewed") {
      continue;
    }
    const amount = readNumber(item.amount_ttc);
    if (typeof amount !== "number" || amount <= 0) {
      continue;
    }
    // OCR evidence 的 amount_ttc 是业务金额主单位，Main Chat 顶部输入框
    // 和后端提交契约使用 minor unit（分）。这里只在 ticket 主表还没刷新时做回填兜底。
    return Math.round(amount * 100);
  }
  return null;
}

function readCurrency(amount: unknown, currency: unknown) {
  const amountObject = readObject(amount);
  return readText(amountObject?.currency) ?? readText(currency) ?? null;
}

function readEvidenceStatus(row: ObjectRecord): MainChatApprovalEvidenceStatus {
  const rawStatus =
    readText(row.card_status) ??
    readText(row.cardStatus) ??
    readText(row.status) ??
    readText(row.evidence_status) ??
    readText(row.evidenceStatus);
  if (!rawStatus) {
    return "pending";
  }
  if (
    rawStatus === "confirmed" ||
    rawStatus === "recognized" ||
    rawStatus === "review_recommended" ||
    rawStatus === "success"
  ) {
    return "recognized";
  }
  if (
    rawStatus === "needs_review" ||
    rawStatus === "reviewed" ||
    rawStatus === "pending_confirmation" ||
    rawStatus === "missing_core_fields"
  ) {
    return "needs_review";
  }
  if (rawStatus === "failed" || rawStatus === "hint" || rawStatus === "error") {
    return "needs_review";
  }
  if (rawStatus === "missing_ocr_result" || rawStatus === "processing") {
    return "processing";
  }
  if (rawStatus === "pending") {
    return "pending";
  }
  return "unknown";
}

function readEvidenceExtractedFields(row: ObjectRecord) {
  const explicitFields = readStringList(row.extracted_fields ?? row.extractedFields);
  if (explicitFields.length > 0) {
    return explicitFields;
  }

  const fields: string[] = [];
  // AI 编辑注释：Review 弹窗和无障碍详情继续使用 extractedFields 白名单。
  // 回款专属字段只在后端已经返回时进入列表，保持“展示已知事实”而不是识别新事实。
  appendEvidenceField(fields, "customer_name", row.customer_name ?? row.customerName);
  appendEvidenceField(fields, "supplier_name", row.supplier_name ?? row.supplierName);
  appendEvidenceField(fields, "invoice_number", row.invoice_number ?? row.invoiceNumber);
  appendEvidenceField(fields, "contract_number", row.contract_number ?? row.contractNumber);
  appendEvidenceField(fields, "bank_reference", row.bank_reference ?? row.bankReference);
  appendEvidenceField(fields, "payment_date", row.payment_date ?? row.paymentDate);
  appendEvidenceField(fields, "invoice_date", row.invoice_date ?? row.invoiceDate);
  appendReceivedAmountField(fields, row.received_amount ?? row.receivedAmount, row.currency);
  appendAmountTtcField(fields, row.amount_ttc ?? row.amountTtc, row.currency);
  appendEvidenceField(fields, "document_type", row.document_type ?? row.documentType ?? row.voucher_type ?? row.voucherType ?? row.material_type ?? row.materialType);
  appendEvidenceField(fields, "currency", row.currency);
  appendEvidenceField(fields, "verification_status", row.verification_status ?? row.verificationStatus);
  appendEvidenceField(fields, "confirmation_status", row.confirmation_status ?? row.confirmationStatus);
  return fields;
}

function appendEvidenceField(fields: string[], key: string, value: unknown) {
  const text = readText(value);
  if (text) {
    fields.push(`${key}: ${text}`);
  }
}

function appendAmountTtcField(fields: string[], value: unknown, currency: unknown) {
  const amount = readNumber(value);
  if (typeof amount !== "number") {
    return;
  }
  const currencyCode = readText(currency);
  fields.push(`amount_ttc: ${amount}${currencyCode ? ` ${currencyCode}` : ""}`);
}

function appendReceivedAmountField(fields: string[], value: unknown, currency: unknown) {
  // AI 编辑注释：received_amount 是回款凭证的到账金额别名。
  // 只把数值格式化进展示字段，不把它和审批申请金额、清账金额或 posted 金额互相替代。
  const amount = readNumber(value);
  if (typeof amount !== "number") {
    return;
  }
  const currencyCode = readText(currency);
  fields.push(`received_amount: ${amount}${currencyCode ? ` ${currencyCode}` : ""}`);
}

function readEvidenceAmountDisplay(
  explicitDisplay: unknown,
  amountValue: unknown,
  currency: string | null,
) {
  const display = readText(explicitDisplay);
  if (display) {
    return display;
  }
  const amount = readNumber(amountValue);
  if (typeof amount !== "number") {
    return null;
  }
  return `${formatEvidenceAmountNumber(amount)}${currency ? ` ${currency}` : ""}`;
}

function formatEvidenceAmountNumber(value: number) {
  return Number.isInteger(value) ? String(value) : String(value);
}

function readEvidenceFileType({
  fileName,
  fileType,
  mimeType,
}: {
  fileName: string;
  fileType: unknown;
  mimeType: unknown;
}) {
  const explicitType = readText(fileType);
  if (explicitType) {
    return explicitType.toUpperCase();
  }
  const normalizedMimeType = readText(mimeType)?.split(";", 1)[0]?.trim().toLowerCase();
  if (normalizedMimeType === "application/pdf") {
    return "PDF";
  }
  if (normalizedMimeType === "image/png") {
    return "PNG";
  }
  if (normalizedMimeType === "image/jpeg" || normalizedMimeType === "image/jpg") {
    return "JPG";
  }
  if (normalizedMimeType === "text/csv") {
    return "CSV";
  }
  const dotIndex = fileName.lastIndexOf(".");
  if (dotIndex >= 0 && dotIndex + 1 < fileName.length) {
    return fileName.slice(dotIndex + 1).toUpperCase();
  }
  return "FILE";
}

function readStringList(value: unknown) {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.flatMap((item) => {
    const text = readText(item);
    return text ? [text] : [];
  });
}

function dedupeStrings(values: string[]) {
  const output: string[] = [];
  const seen = new Set<string>();
  for (const value of values) {
    if (!value || seen.has(value)) {
      continue;
    }
    seen.add(value);
    output.push(value);
  }
  return output;
}

function readObject(value: unknown): ObjectRecord | null {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as ObjectRecord;
  }
  return null;
}

function readText(value: unknown) {
  if (typeof value !== "string") {
    return null;
  }
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function readNumber(value: unknown) {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function readBoolean(value: unknown) {
  return typeof value === "boolean" ? value : null;
}

function isPositiveInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value > 0;
}
