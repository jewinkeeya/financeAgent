import type { ApprovalTicketDetailResponseContract } from "@keeya/contracts";

import { type ProjectTranslator } from "@/i18n/translator";
import { formatApprovalCurrency, formatApprovalLabel } from "@/lib/approvals-display";
import { buildInvoiceDetailRoute } from "@/lib/invoice-detail-navigation";

export type VoucherInformationTone = "default" | "success" | "warning" | "destructive";
export type VoucherInformationRow = {
  iconLabel: string;
  key: string;
  primaryLine: string;
  secondaryLine: string;
  sourceMeta: string;
  sourceTitle: string;
  statusLabel: string;
  tagLabels: string[];
  tone: VoucherInformationTone;
  voucherDetailHref?: string;
};

// AI 编辑注释：这些规则命中仍保留在审批详情 payload / 审计上下文中，
// 这里只控制它们不要进入 Voucher information 的“凭证文件行”投影。
const HIDDEN_VOUCHER_RULE_HIT_CODES = new Set([
  "workflow_context_snapshot",
  "ocr_evidence_precheck",
  "collection_receivable_precheck",
]);

export function buildVoucherInformationRows({
  approvalId,
  approvalDetailHref,
  detail,
  items,
  locale,
  t,
}: {
  approvalId: string;
  approvalDetailHref?: string;
  detail: ApprovalTicketDetailResponseContract;
  items: Record<string, unknown>[];
  locale: string;
  t: ProjectTranslator;
}): VoucherInformationRow[] {
  // AI 编辑注释：Voucher information 的主列表按“凭证文件”组织。
  // `risk_tag:*` 是审批预审给这张凭证补充的风险标签，不是另一条凭证数据；
  // 因此这里先构造 evidence row，再只把非 risk_tag 的系统检查保留为独立 SYS row。
  return [
    ...items.map((item, index) =>
      buildVoucherEvidenceRow({ approvalDetailHref, approvalId, detail, item, items, index, locale, t }),
    ),
    ...detail.rule_hits
      .filter((ruleHit) => isDisplayableVoucherRuleHit(ruleHit) && !isVoucherRiskTagRuleHit(ruleHit))
      .map((ruleHit) => buildVoucherRuleRow({ ruleHit, t })),
  ];
}

function buildVoucherEvidenceRow({
  approvalId,
  approvalDetailHref,
  detail,
  item,
  items,
  index,
  locale,
  t,
}: {
  approvalId: string;
  approvalDetailHref?: string;
  detail: ApprovalTicketDetailResponseContract;
  item: Record<string, unknown>;
  items: Record<string, unknown>[];
  index: number;
  locale: string;
  t: ProjectTranslator;
}): VoucherInformationRow {
  const sourceName = readString(item.source_name) ?? t("voucherFallbackFileName", { index: index + 1 });
  const documentType = readEvidenceDocumentType(item, t);
  const status = readString(item.evidence_status) ?? readString(item.verification_status);
  const statusLabel = resolveEvidenceStatusLabel(status, t);
  const amountMinor = readEvidenceAmountMinor(item);
  const amountDisplay =
    amountMinor == null
      ? t("voucherFieldUnknown")
      : formatApprovalCurrency(amountMinor, readString(item.currency) ?? "EUR", locale);
  const supplierName = readString(item.supplier_name) ?? t("voucherFieldUnknown");
  const invoiceDate = readString(item.invoice_date) ?? t("voucherFieldUnknown");
  const invoiceId = readString(item.invoice_id);
  const invoiceNumber = readString(item.invoice_number);
  const supplierVatTaxId = readString(item.supplier_tva_no);
  const supplierLegalId = readString(item.supplier_siren);
  const businessReference = invoiceNumber ? `${t("invoiceNumber")} ${invoiceNumber}` : null;
  const warningCodes = readStringList(item.warning_codes);
  const blockingCodes = readStringList(item.blocking_codes);
  const evidenceHints = [...blockingCodes, ...warningCodes];
  if (isCustomerCollectionApproval(detail)) {
    return buildCollectionEvidenceRow({
      approvalDetailHref,
      approvalId,
      detail,
      documentType,
      evidenceHints,
      index,
      item,
      items,
      locale,
      sourceName,
      status,
      statusLabel,
      t,
    });
  }
  const secondaryFacts = [
    `${t("voucherDateLabel")} ${invoiceDate}`,
    `${t("voucherTypeLabel")} ${documentType}`,
    businessReference,
  ].filter((value): value is string => Boolean(value));
  const sourceMetaFacts = buildSupplierIdentityFacts({
    supplierLegalId,
    supplierVatTaxId,
    t,
  });
  // AI 编辑注释：详情页的凭证行允许展示 OCR/状态摘要和风险标签，但业务字段仍只来自
  // 后端 evidence item；查看动作也只使用正式 invoice_id 进入凭证详情，避免拿 source_file_id 误跳。
  return {
    iconLabel: readEvidenceIconLabel(item, sourceName),
    key: `evidence:${invoiceId ?? readString(item.source_file_id) ?? index}`,
    primaryLine: `${t("voucherMerchantLabel")} ${supplierName} · ${t("voucherTaxIncludedLabel")} ${amountDisplay}`,
    secondaryLine: secondaryFacts.join(" · "),
    sourceMeta: evidenceHints.length
      ? evidenceHints.join(" · ")
      : sourceMetaFacts.length
        ? sourceMetaFacts.join(" · ")
        : statusLabel,
    sourceTitle: documentType === t("voucherTypeFallback") ? sourceName : `${documentType} ${sourceName}`,
    statusLabel,
    tagLabels: buildVoucherRiskTagLabels({ detail, item, items }),
    tone: getEvidenceBadgeVariant(status),
    voucherDetailHref: invoiceId ? buildVoucherInvoiceDetailHref(invoiceId, approvalId, approvalDetailHref) : undefined,
  };
}

function buildCollectionEvidenceRow({
  approvalId,
  approvalDetailHref,
  detail,
  documentType,
  evidenceHints,
  index,
  item,
  items,
  locale,
  sourceName,
  status,
  statusLabel,
  t,
}: {
  approvalId: string;
  approvalDetailHref?: string;
  detail: ApprovalTicketDetailResponseContract;
  documentType: string;
  evidenceHints: string[];
  index: number;
  item: Record<string, unknown>;
  items: Record<string, unknown>[];
  locale: string;
  sourceName: string;
  status: string | null;
  statusLabel: string;
  t: ProjectTranslator;
}): VoucherInformationRow {
  // AI 编辑注释：回款 evidence 的主语是客户回款材料，而不是供应商发票。
  // 因此这里单独组装客户、到账金额、合同/发票号和银行回单引用；这些字段只来自
  // 后端 evidence item，不从文件名或聊天文本推断，避免把展示摘要误当业务真相。
  const customerName =
    readString(item.customer_name) ?? readString(item.customerName) ?? t("voucherFieldUnknown");
  const amountMinor = readCollectionAmountMinor(item);
  const amountDisplay =
    amountMinor == null
      ? t("voucherFieldUnknown")
      : formatApprovalCurrency(amountMinor, readString(item.currency) ?? "EUR", locale);
  const paymentDate =
    readString(item.payment_date)
    ?? readString(item.received_at)
    ?? readString(item.invoice_date)
    ?? t("voucherFieldUnknown");
  const invoiceNumber = readString(item.invoice_number);
  const contractNumber = readString(item.contract_number) ?? readString(item.contractNo);
  const bankReference = readString(item.bank_reference) ?? readString(item.receipt_reference);
  const materialType =
    readString(item.material_type)
    ?? readString(item.voucher_type)
    ?? (documentType === t("voucherTypeFallback") ? null : documentType);
  const invoiceId = readString(item.invoice_id);
  const secondaryFacts = [
    `${t("voucherDateLabel")} ${paymentDate}`,
    invoiceNumber ? `${t("invoiceNumber")} ${invoiceNumber}` : null,
    contractNumber ? `${t("collectionContractLabel")} ${contractNumber}` : null,
  ].filter((value): value is string => Boolean(value));
  const sourceMetaFacts = [
    ...evidenceHints,
    bankReference ? `${t("collectionBankReferenceLabel")} ${bankReference}` : null,
    materialType ? `${t("voucherTypeLabel")} ${materialType}` : null,
  ].filter((value): value is string => Boolean(value));
  return {
    iconLabel: readEvidenceIconLabel(item, sourceName),
    key: `evidence:${invoiceId ?? readString(item.source_file_id) ?? index}`,
    primaryLine: `${t("collectionCustomerLabel")} ${customerName} · ${t("collectionReceivedAmountLabel")} ${amountDisplay}`,
    secondaryLine: secondaryFacts.join(" · "),
    sourceMeta: sourceMetaFacts.length ? sourceMetaFacts.join(" · ") : statusLabel,
    sourceTitle: materialType ? `${materialType} ${sourceName}` : sourceName,
    statusLabel,
    tagLabels: buildVoucherRiskTagLabels({ detail, item, items }),
    tone: getEvidenceBadgeVariant(status),
    voucherDetailHref: invoiceId
      ? buildVoucherInvoiceDetailHref(invoiceId, approvalId, approvalDetailHref)
      : undefined,
  };
}

function isCustomerCollectionApproval(detail: ApprovalTicketDetailResponseContract) {
  return detail.ticket.ticket_type === "customer_collection";
}

function buildVoucherInvoiceDetailHref(invoiceId: string, approvalId: string, approvalDetailHref?: string) {
  // AI 编辑注释：审批详情进入发票详情时必须携带当前审批单地址，
  // 这样用户核对完原件后，返回动作才能回到同一张审批单继续决策，
  // 而不是被强制送回发票列表打断审批上下文。
  return buildInvoiceDetailRoute(invoiceId, {
    kind: "approvals",
    returnTo: approvalDetailHref ?? `/app/approvals/${encodeURIComponent(approvalId)}`,
  });
}

function buildVoucherRuleRow({
  ruleHit,
  t,
}: {
  ruleHit: ApprovalTicketDetailResponseContract["rule_hits"][number];
  t: ProjectTranslator;
}): VoucherInformationRow {
  const resultLabel = formatApprovalLabel(ruleHit.hit_result);
  const tone = getRuleHitBadgeVariant(ruleHit.hit_result);
  return {
    iconLabel: "SYS",
    key: `rule:${ruleHit.id}`,
    primaryLine: ruleHit.reason ?? t("voucherRulePrimaryFallback", { result: resultLabel }),
    secondaryLine: t("voucherRuleSecondary"),
    sourceMeta: t("voucherRuleMeta", { result: resultLabel }),
    sourceTitle: formatApprovalLabel(ruleHit.rule_code),
    statusLabel: tone === "success" ? t("voucherStatusChecked") : t("voucherStatusReviewNeeded"),
    tagLabels: [],
    tone,
  };
}

function buildVoucherRiskTagLabels({
  detail,
  item,
  items,
}: {
  detail: ApprovalTicketDetailResponseContract;
  item: Record<string, unknown>;
  items: Record<string, unknown>[];
}) {
  // AI 编辑注释：风险标签归属优先使用后端显式 source_file_id。
  // 旧的 rule_hit 只有 ticket 级 risk_tag 时，只有单凭证场景才自动挂到该凭证，
  // 避免多凭证审批里把无法定位的风险错误标到每一张材料上。
  return dedupeStrings(
    detail.rule_hits
      .filter(isVoucherRiskTagRuleHit)
      .filter((ruleHit) => isRiskTagForVoucherItem({ detail, item, items, ruleHit }))
      .map((ruleHit) => formatApprovalLabel(readRiskTagCode(ruleHit))),
  );
}

function isRiskTagForVoucherItem({
  detail,
  item,
  items,
  ruleHit,
}: {
  detail: ApprovalTicketDetailResponseContract;
  item: Record<string, unknown>;
  items: Record<string, unknown>[];
  ruleHit: ApprovalTicketDetailResponseContract["rule_hits"][number];
}) {
  const targetSourceFileIds = readRiskTagTargetSourceFileIds({ detail, ruleHit });
  if (targetSourceFileIds.length > 0) {
    const sourceFileId = readString(item.source_file_id);
    return sourceFileId ? targetSourceFileIds.includes(sourceFileId) : false;
  }
  return items.length === 1;
}

function readRiskTagTargetSourceFileIds({
  detail,
  ruleHit,
}: {
  detail: ApprovalTicketDetailResponseContract;
  ruleHit: ApprovalTicketDetailResponseContract["rule_hits"][number];
}) {
  const snapshot = ruleHit.snapshot_json;
  const explicitTargets = [
    ...readStringList(snapshot.source_file_ids),
    ...readStringList(snapshot.sourceFileIds),
    ...readStringList(snapshot.affected_source_file_ids),
    ...readStringList(snapshot.affectedSourceFileIds),
  ];
  const singleTarget = readString(snapshot.source_file_id) ?? readString(snapshot.sourceFileId);
  const duplicateClaimTargets =
    readRiskTagCode(ruleHit) === "duplicate_claim"
      ? readStringList(detail.workflow_context?.duplicate_claim_source_file_ids)
      : [];
  return dedupeStrings([
    ...explicitTargets,
    ...(singleTarget ? [singleTarget] : []),
    ...duplicateClaimTargets,
  ]);
}

function readRiskTagCode(ruleHit: ApprovalTicketDetailResponseContract["rule_hits"][number]) {
  const snapshotTag = readString(ruleHit.snapshot_json.risk_tag);
  return snapshotTag ?? ruleHit.rule_code.replace(/^risk_tag:/, "");
}

function isVoucherRiskTagRuleHit(
  ruleHit: ApprovalTicketDetailResponseContract["rule_hits"][number],
) {
  return ruleHit.rule_code.startsWith("risk_tag:");
}

function isDisplayableVoucherRuleHit(
  ruleHit: ApprovalTicketDetailResponseContract["rule_hits"][number],
) {
  // AI 编辑注释：Voucher information 的行模型只承载用户可识别的凭证文件。
  // 这些 rule_hit 仍属于审批上下文和审计结果，但不应被投影成 SYS 凭证行；
  // 尤其回款应收预检会描述客户 / 银行引用风险，放在凭证列表里会误导用户以为多了一份材料。
  return !HIDDEN_VOUCHER_RULE_HIT_CODES.has(ruleHit.rule_code);
}

function readEvidenceDocumentType(item: Record<string, unknown>, t: ProjectTranslator) {
  return (
    readString(item.voucher_type)
    ?? readString(item.voucherType)
    ?? readString(item.document_type)
    ?? readString(item.documentType)
    ?? t("voucherTypeFallback")
  );
}

function readEvidenceIconLabel(item: Record<string, unknown>, sourceName: string) {
  const fileType = readString(item.file_type) ?? readString(item.fileType);
  if (fileType) {
    return fileType.toUpperCase();
  }
  const extension = sourceName.split(".").pop();
  return extension && extension.length <= 4 ? extension.toUpperCase() : "FILE";
}

function buildSupplierIdentityFacts({
  supplierLegalId,
  supplierVatTaxId,
  t,
}: {
  supplierLegalId: string | null;
  supplierVatTaxId: string | null;
  t: ProjectTranslator;
}) {
  // AI 编辑注释：审批摘要里只展示能帮助识别供应商的最小身份信息。
  // VAT / Tax ID 常包含国家前缀，而 legal id 可能是不带前缀的同一串号码；
  // 这种场景只保留 Tax ID，避免把同一个税号渲染成两条不同事实。
  if (supplierVatTaxId && supplierLegalId && isSameSupplierIdentity(supplierVatTaxId, supplierLegalId)) {
    return [`${t("taxId")} ${supplierVatTaxId}`];
  }
  return [
    supplierVatTaxId ? `${t("taxId")} ${supplierVatTaxId}` : null,
    supplierLegalId ? `${t("supplierLegalId")} ${supplierLegalId}` : null,
  ].filter((value): value is string => Boolean(value));
}

function isSameSupplierIdentity(left: string, right: string) {
  const normalizedLeft = normalizeSupplierIdentity(left);
  const normalizedRight = normalizeSupplierIdentity(right);
  return Boolean(normalizedLeft && normalizedLeft === normalizedRight);
}

function normalizeSupplierIdentity(value: string) {
  const compactValue = value.toUpperCase().replace(/[^A-Z0-9]/g, "");
  return compactValue.replace(/^[A-Z]{2}(?=\d)/, "");
}

function readStringList(value: unknown) {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function dedupeStrings(values: string[]) {
  return Array.from(new Set(values.filter((value) => value.trim() !== "")));
}

function resolveEvidenceStatusLabel(status: string | null, t: ProjectTranslator) {
  if (!status) {
    return t("voucherStatusUnknown");
  }
  const normalizedStatus = status.toLowerCase();
  if (["confirmed", "identified", "pass", "ready"].includes(normalizedStatus)) {
    return t("voucherStatusConfirmed");
  }
  if (normalizedStatus === "review_recommended") {
    return t("voucherStatusChecked");
  }
  if (["missing_ocr_result", "processing", "running", "pending"].includes(normalizedStatus)) {
    return t("voucherStatusProcessing");
  }
  if (["fail", "failed", "blocked", "invalid"].includes(normalizedStatus)) {
    return t("voucherStatusFailed");
  }
  return t("voucherStatusReviewNeeded");
}

function getEvidenceBadgeVariant(status: string | null) {
  if (!status) {
    return "default" as const;
  }
  const normalizedStatus = status.toLowerCase();
  if (["confirmed", "identified", "pass", "ready"].includes(normalizedStatus)) {
    return "success" as const;
  }
  if (["fail", "failed", "blocked", "invalid"].includes(normalizedStatus)) {
    return "destructive" as const;
  }
  return "warning" as const;
}

function getRuleHitBadgeVariant(status: string | null) {
  if (!status) {
    return "default" as const;
  }
  const normalizedStatus = status.toLowerCase();
  if (["pass", "passed", "ok", "ready"].includes(normalizedStatus)) {
    return "success" as const;
  }
  if (["blocked", "fail", "failed"].includes(normalizedStatus)) {
    return "destructive" as const;
  }
  return "warning" as const;
}

function readEvidenceAmountMinor(item: Record<string, unknown>) {
  if (typeof item.amount_minor === "number") {
    return item.amount_minor;
  }
  return typeof item.amount_ttc === "number" ? Math.round(item.amount_ttc * 100) : null;
}

function readCollectionAmountMinor(item: Record<string, unknown>) {
  // AI 编辑注释：回款材料可能来自银行回单、客户说明或发票结构化结果。
  // 优先读取已归一化的 received_amount_minor；只有缺失时才回到通用凭证金额字段，
  // 且这里只格式化展示，不做到账确认或应收核销计算。
  if (typeof item.received_amount_minor === "number") {
    return item.received_amount_minor;
  }
  return readEvidenceAmountMinor(item);
}

function readString(value: unknown) {
  return typeof value === "string" && value.trim() ? value : null;
}
