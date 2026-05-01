import type { PcgCategoryListItemContract, TransactionListItemContract } from "@keeya/contracts";

import type { LocaleCode } from "@/i18n/locales";
import type { ProjectTranslator } from "@/i18n/translator";
import { buildInvoiceDetailRoute } from "@/lib/invoice-detail-navigation";
import type { TransactionDetailSnapshot, TransactionListFilters } from "@/lib/transactions-api";

const DEFAULT_PAGE_SIZE = 10;
const ALL_RANGE_PERIOD_FROM = "2000-01-01";
const ALL_RANGE_PERIOD_TO = "2099-12-31";

export type TransactionRangePreset = "all" | "this_month" | "last_month" | "this_quarter" | "custom";

export type TransactionOverviewMetric = {
  detail: string;
  key: string;
  label: string;
  tone: "negative" | "neutral" | "positive";
  value: string;
};

export type TransactionReconciliationPresentation = {
  action: "confirm" | "open" | "review";
  confidenceValue: string | null;
  candidateCount: number | null;
  label: string;
  sourceLabel: string | null;
  tone: "danger" | "neutral" | "success" | "warning";
};

export type TransactionDetailFact = {
  key: string;
  label: string;
  span: "full" | "half";
  value: string;
};

export type TransactionLinkedEvidenceCard = {
  badgeLabel: string;
  href: string;
  key: "approval" | "invoice";
  kindLabel: string;
  metaLine: string;
  primaryLine: string;
  title: string;
};

export type TransactionPrimaryStatusMeta = {
  statusLabel: string;
  statusVariant: "default" | "success" | "warning";
};

export type TransactionManualActionItem = {
  key: "allocation" | "classification" | "reconciliation";
  statusLabel: string;
  tone: "neutral" | "warning";
};

export const TRANSACTION_RANGE_PRESETS: Exclude<TransactionRangePreset, "custom">[] = [
  "all",
  "this_month",
  "last_month",
  "this_quarter",
];

export function buildCurrentMonthTransactionFilters(referenceDate = new Date()): TransactionListFilters {
  // 列表页默认只打开“当前月”窗口，
  // 既符合 PRD09 的常见财务操作习惯，也避免首次进入就把全部历史流水一次性拉回前端。
  const year = referenceDate.getFullYear();
  const month = referenceDate.getMonth();
  const periodFrom = new Date(year, month, 1);
  const periodTo = new Date(year, month + 1, 0);
  return {
    page: 1,
    page_size: DEFAULT_PAGE_SIZE,
    period_from: toDateInputValue(periodFrom),
    period_to: toDateInputValue(periodTo),
  };
}

export function buildTransactionFiltersForPreset(
  preset: Exclude<TransactionRangePreset, "custom">,
  referenceDate = new Date(),
): TransactionListFilters {
  // AI 编辑注释：顶部时间快捷筛选只是日期窗口的 UI 入口，
  // 仍然必须落回共享交易列表 adapter 认可的 `period_from / period_to` 查询参数，
  // 不能在浏览器内做“看起来像全部”的伪过滤。
  if (preset === "all") {
    return {
      page: 1,
      page_size: DEFAULT_PAGE_SIZE,
      period_from: ALL_RANGE_PERIOD_FROM,
      period_to: ALL_RANGE_PERIOD_TO,
    };
  }
  if (preset === "this_month") {
    return buildCurrentMonthTransactionFilters(referenceDate);
  }

  const year = referenceDate.getFullYear();
  const month = referenceDate.getMonth();

  if (preset === "last_month") {
    return {
      page: 1,
      page_size: DEFAULT_PAGE_SIZE,
      period_from: toDateInputValue(new Date(year, month - 1, 1)),
      period_to: toDateInputValue(new Date(year, month, 0)),
    };
  }

  const quarterStartMonth = Math.floor(month / 3) * 3;
  return {
    page: 1,
    page_size: DEFAULT_PAGE_SIZE,
    period_from: toDateInputValue(new Date(year, quarterStartMonth, 1)),
    period_to: toDateInputValue(new Date(year, quarterStartMonth + 3, 0)),
  };
}

export function buildCategoryLookup(items: PcgCategoryListItemContract[]) {
  // 列表页除了金额和状态，还需要把 `pcg_code` 还原成用户可读的科目标签与配色。
  // 这里把目录转成按编码索引的 Map，避免每一行都线性扫描整个 PCG 列表。
  return new Map(items.map((item) => [item.pcg_code, item]));
}

export function formatTransactionStatusLabel(value: string | null | undefined) {
  // 页面只做轻量显示格式化，不引入新的业务翻译表，
  // 这样状态码仍然与后端返回值一一对应，排查接口问题时更容易对照。
  if (!value) {
    return "—";
  }
  return value.replaceAll("_", " ").replaceAll("-", " ");
}

export function getTransactionBadgeVariant(value: string | null | undefined) {
  // 这里故意只维护“成功 / 警示”两档视觉语义，
  // 避免前端把状态机扩写成新的业务判断；新增状态仍应先以后端契约为准。
  if (!value) {
    return "default" as const;
  }
  if (
    value === "matched"
    || value === "auto_classified"
    || value === "user_corrected"
    || value === "ready_for_accounting_event"
  ) {
    return "success" as const;
  }
  return "warning" as const;
}

export function formatTransactionAmount(
  amountMinor: number,
  currency: string,
  locale: LocaleCode,
  options?: { absolute?: boolean },
) {
  // AI 编辑注释：流水列表和概览卡片都必须显示后端返回的真实币种；
  // 若当前页出现负数支出卡片，只允许通过 `absolute` 控制展示形式，
  // 不能把币种或金额在前端改写成新的业务口径。
  const resolvedAmountMinor = options?.absolute ? Math.abs(amountMinor) : amountMinor;
  return new Intl.NumberFormat(locale, {
    currency,
    maximumFractionDigits: 2,
    minimumFractionDigits: 2,
    style: "currency",
  }).format(resolvedAmountMinor / 100);
}

export function formatTransactionDate(value: string, locale: LocaleCode) {
  // AI 编辑注释：列表页日期列统一走 locale 感知的短日期格式，
  // 避免在法语环境继续出现英语/美式日期顺序，且不在页面层散写 `toLocaleDateString`。
  return new Intl.DateTimeFormat(locale, {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
  }).format(new Date(value));
}

export function formatTransactionListDate(value: string) {
  // AI 编辑注释：流水表格按参考图使用“月/日”紧凑日期，
  // 这样首屏的扫描节奏更像台账，而完整日期仍保留给详情页和筛选面板。
  const date = new Date(value);
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${month}/${day}`;
}

export function buildTransactionOverviewMetrics(
  items: TransactionListItemContract[],
  locale: LocaleCode,
  t: ProjectTranslator,
): TransactionOverviewMetric[] {
  // AI 编辑注释：概览卡片只允许基于“当前页真实返回的交易行”做轻量聚合，
  // 不去推断整个账期总额，也不跨页补算不存在的金额，避免把 UI 摘要误写成财务真相。
  const sharedCurrency = getSharedCurrency(items);
  let incomeMinor = 0;
  let expenseMinor = 0;
  let netMinor = 0;

  for (const item of items) {
    netMinor += item.amount_minor;
    if (item.amount_minor >= 0) {
      incomeMinor += item.amount_minor;
      continue;
    }
    expenseMinor += Math.abs(item.amount_minor);
  }

  const amountDetail = sharedCurrency ? t("overviewCurrentPage") : t("overviewMixedCurrencies");
  return [
    {
      detail: amountDetail,
      key: "income",
      label: t("overviewIncome"),
      tone: "positive",
      value: sharedCurrency ? formatTransactionAmount(incomeMinor, sharedCurrency, locale, { absolute: true }) : "—",
    },
    {
      detail: amountDetail,
      key: "expenses",
      label: t("overviewExpenses"),
      tone: "neutral",
      value: sharedCurrency ? formatTransactionAmount(expenseMinor, sharedCurrency, locale, { absolute: true }) : "—",
    },
    {
      detail: amountDetail,
      key: "net",
      label: t("overviewNet"),
      tone: netMinor < 0 ? "negative" : "positive",
      value: sharedCurrency ? formatTransactionAmount(netMinor, sharedCurrency, locale) : "—",
    },
    {
      detail: t("overviewVisibleRows"),
      key: "transactions",
      label: t("overviewTransactions"),
      tone: "neutral",
      value: String(items.length),
    },
  ];
}

export function buildTransactionReconciliationPresentation(
  transaction: Pick<
    TransactionListItemContract,
    | "allocation_confidence"
    | "allocation_status"
    | "candidate_count"
    | "match_confidence"
    | "match_score"
    | "match_source"
    | "match_status"
    | "reconciliation_status"
  >,
): TransactionReconciliationPresentation {
  // AI 编辑注释：列表的对账列只做展示归纳，不在前端重算匹配结果；
  // 这里把后端投影的状态、AI 分数和 allocation 确认状态压成视觉语义，
  // 真正的审批单选择与金额分摊仍由后续手工对账写接口负责。
  const statusLabel = formatTransactionStatusLabel(transaction.reconciliation_status);
  const normalizedStatus = normalizeStatusCode(transaction.reconciliation_status);
  const normalizedConfidence = normalizeStatusCode(transaction.match_confidence);
  const candidateCount = transaction.candidate_count ?? null;
  const hasConfirmedAllocation = transaction.allocation_status === "confirmed";
  const isMatched =
    normalizedStatus === "matched"
    || normalizedStatus === "ready for accounting event"
    || hasConfirmedAllocation;
  const isIncomplete =
    normalizedStatus.includes("missing")
    || normalizedStatus.includes("pending")
    || normalizedStatus.includes("unmatched");
  const needsReview =
    transaction.allocation_status === "draft"
    || normalizedStatus.includes("partial")
    || normalizedConfidence === "medium"
    || normalizedConfidence === "low"
    || (candidateCount ?? 0) > 1;
  const confidenceValue = formatReconciliationConfidence(
    transaction.match_score,
    transaction.allocation_confidence,
  );

  if (isMatched && !needsReview) {
    return {
      action: "open",
      candidateCount,
      confidenceValue,
      label: statusLabel,
      sourceLabel: formatOptionalSource(transaction.match_source),
      tone: "success",
    };
  }

  if (needsReview) {
    return {
      action: "review",
      candidateCount,
      confidenceValue,
      label: statusLabel,
      sourceLabel: formatOptionalSource(transaction.match_source),
      tone: "warning",
    };
  }

  return {
    action: "confirm",
    candidateCount,
    confidenceValue,
    label: statusLabel,
    sourceLabel: formatOptionalSource(transaction.match_source),
    tone: isIncomplete ? "danger" : "neutral",
  };
}

export function buildTransactionDetailFacts(
  snapshot: TransactionDetailSnapshot,
  locale: LocaleCode,
  t: ProjectTranslator,
): TransactionDetailFact[] {
  const { transaction } = snapshot;

  // AI 编辑注释：详情页事实卡只组合银行流水本体字段，
  // 不混入 PCG、分类来源、票据要求或分类状态等凭证/审批处理结论。
  // 这样用户能先确认“银行实际发生了什么”，再到右侧查看它关联到哪张审批或票据。
  return [
    {
      key: "amount",
      label: t("amount"),
      span: "half",
      value: formatTransactionAmount(transaction.amount_minor, transaction.currency, locale),
    },
    {
      key: "booked_at",
      label: t("date"),
      span: "half",
      value: formatTransactionDate(transaction.booked_at, locale),
    },
    {
      key: "counterparty",
      label: t("counterparty"),
      span: "half",
      value: transaction.counterparty_name ?? "—",
    },
    {
      key: "bank_reference",
      label: t("bankReference"),
      span: "half",
      value: transaction.bank_reference ?? "—",
    },
    {
      key: "transaction_id",
      label: t("transactionRecordId"),
      span: "full",
      value: transaction.id,
    },
    {
      key: "description",
      label: t("columnDescription"),
      span: "full",
      value: transaction.description ?? "—",
    },
  ];
}

export function buildTransactionLinkedEvidenceCards(
  snapshot: TransactionDetailSnapshot,
  locale: LocaleCode,
  t: ProjectTranslator,
): TransactionLinkedEvidenceCard[] {
  const { linked_invoice: linkedInvoice, transaction } = snapshot;
  const cards: TransactionLinkedEvidenceCard[] = [];
  const linkedInvoiceAmount =
    linkedInvoice?.amount_minor == null || !linkedInvoice.currency
      ? "—"
      : formatTransactionAmount(linkedInvoice.amount_minor, linkedInvoice.currency, locale);
  const linkedInvoiceLabel = linkedInvoice?.invoice_number ?? linkedInvoice?.id ?? t("linked");

  // AI 编辑注释：关联证据区只展示用户可点击回看的业务对象卡片。
  // 匹配来源、候选数、置信度等对账诊断字段不在流水详情主视图展开，
  // 避免用户把内部匹配过程误读成需要在流水上确认的分类或审批决策。
  if (linkedInvoice) {
    cards.push({
      badgeLabel: t("evidenceInvoiceBadge"),
      // AI 编辑注释：流水详情里的发票证据卡属于“从流水对象跳去核对凭证”的二级入口。
      // 这里把当前流水详情地址一起编码到发票详情链接里，保证用户返回时能回到同一条流水，
      // 继续处理关联审批或对账判断，而不是被送回发票列表丢失上下文。
      href: buildInvoiceDetailRoute(linkedInvoice.id, {
        kind: "transactions",
        returnTo: `/app/artifacts/transactions/${encodeURIComponent(transaction.id)}`,
      }),
      key: "invoice",
      kindLabel: t("matchedInvoices"),
      metaLine: [
        linkedInvoice.invoice_date ? formatTransactionDate(linkedInvoice.invoice_date, locale) : "—",
        t("reviewInvoice"),
      ].join(" · "),
      primaryLine: [linkedInvoice.supplier_name ?? "—", linkedInvoiceAmount].join(" — "),
      title: linkedInvoiceLabel,
    });
  }

  if (snapshot.approval_ticket_id) {
    cards.push({
      badgeLabel: t("evidenceApprovalBadge"),
      href: `/app/approvals/${encodeURIComponent(snapshot.approval_ticket_id)}`,
      key: "approval",
      kindLabel: t("reviewQueue"),
      metaLine: formatTransactionStatusLabel(transaction.reconciliation_status),
      primaryLine: t("reviewQueueDescription"),
      title: snapshot.approval_ticket_id,
    });
  }

  return cards;
}

export function getTransactionPrimaryStatusMeta(
  transaction: Pick<TransactionListItemContract, "classification_status" | "reconciliation_status">,
): TransactionPrimaryStatusMeta {
  // AI 编辑注释：详情页顶部只展示一个主状态胶囊，且只表达银行流水与业务对象的对账状态。
  // 分类状态属于凭证/审批处理结论，不再作为流水详情的兜底状态。
  const statusValue = transaction.reconciliation_status;
  return {
    statusLabel: formatTransactionStatusLabel(statusValue),
    statusVariant: getTransactionBadgeVariant(statusValue),
  };
}

export function isTransactionManualReconciliationAvailable(
  transaction: Pick<TransactionListItemContract, "allocation_status" | "reconciliation_status">,
) {
  // AI 编辑注释：详情页只能消费后端 detail API 已投影的 reconciliation_status，
  // 不能把单条 allocation line 的 confirmed 状态等同于整笔流水已经 fully matched。
  // 部分匹配仍需要允许财务回到抽屉继续增删分录和调整金额。
  const normalizedStatus = normalizeStatusCode(transaction.reconciliation_status);
  if (!normalizedStatus || normalizedStatus === "—") {
    return false;
  }
  return normalizedStatus !== "matched" && normalizedStatus !== "ready for accounting event";
}

export function buildTransactionManualActionItems(
  transaction: Pick<
    TransactionListItemContract,
    | "allocation_group_id"
    | "allocation_status"
    | "candidate_count"
    | "classification_status"
    | "match_status"
    | "pcg_code"
    | "reconciliation_status"
  >,
): TransactionManualActionItem[] {
  // AI 编辑注释：人工待办只从 detail/list API 已返回的正式状态字段归纳，
  // 不在前端创造新的财务状态，也不把用户未保存的表单草稿当成“已处理”。
  // 三类待办拆开返回，便于详情页分别受 `classification.reclassify`
  // 和 `reconciliation.run` 权限控制。
  const items: TransactionManualActionItem[] = [];
  const classificationStatus = normalizeStatusCode(transaction.classification_status);
  if (
    !transaction.pcg_code
    || classificationStatus === "pending"
    || classificationStatus === "classification failed"
  ) {
    items.push({
      key: "classification",
      statusLabel: formatTransactionStatusLabel(transaction.classification_status),
      tone: "warning",
    });
  }

  if (isTransactionManualReconciliationAvailable(transaction)) {
    items.push({
      key: "reconciliation",
      statusLabel: formatTransactionStatusLabel(transaction.reconciliation_status),
      tone: "warning",
    });
  }

  const allocationStatus = normalizeStatusCode(transaction.allocation_status);
  const matchStatus = normalizeStatusCode(transaction.match_status);
  const needsAllocationReview =
    allocationStatus !== "confirmed"
    && (
      Boolean(transaction.allocation_group_id)
      || (transaction.candidate_count ?? 0) > 1
      || matchStatus === "multiple candidates"
      || matchStatus === "partial match"
    );
  if (needsAllocationReview) {
    items.push({
      key: "allocation",
      statusLabel: formatTransactionStatusLabel(transaction.allocation_status),
      tone: "warning",
    });
  }

  return items;
}

function getSharedCurrency(items: TransactionListItemContract[]) {
  const [firstItem] = items;
  if (!firstItem) {
    return "EUR";
  }
  return items.every((item) => item.currency === firstItem.currency) ? firstItem.currency : null;
}

function normalizeStatusCode(value: string | null | undefined) {
  return formatTransactionStatusLabel(value).trim().toLowerCase();
}

function formatReconciliationConfidence(
  matchScore: number | null | undefined,
  allocationConfidence: number | null | undefined,
) {
  if (typeof matchScore === "number" && Number.isFinite(matchScore)) {
    return `${Math.round(matchScore)}%`;
  }
  if (typeof allocationConfidence === "number" && Number.isFinite(allocationConfidence)) {
    return `${Math.round(allocationConfidence * 100)}%`;
  }
  return null;
}

function formatOptionalSource(value: string | null | undefined) {
  if (!value) {
    return null;
  }
  return formatTransactionStatusLabel(value);
}

function toDateInputValue(value: Date) {
  const year = value.getFullYear();
  const month = String(value.getMonth() + 1).padStart(2, "0");
  const day = String(value.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}
