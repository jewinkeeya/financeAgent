import type { MainChatReportMetricKey } from "@/lib/main-chat-report-result-card";

export type MainChatReportCardLanguage = "en" | "zh";

export type MetricCopy = {
  label: string;
  helper: string;
};

export type MainChatReportCardCopy = {
  additionalReportsLabel: string;
  cashBasisDisclaimer: string;
  combinedReportTitleLabel: string;
  exportExcelLabel: string;
  exportFailedLabel: string;
  exportPdfLabel: string;
  errorBadgeLabel: string;
  generatedArtifactLabel: string;
  generatedTitle: (period: string, reportTypeLabel: string) => string;
  metricLabels: Partial<Record<MainChatReportMetricKey, MetricCopy>>;
  openDetailLabel: string;
  periodFallback: string;
  reportTypeLabels: Record<string, string>;
  reportTypeTitleLabels: Record<string, string>;
  sourceModeLabel: string;
  sourceModeValues: Record<string, string>;
  verificationStatusValues: Record<string, string>;
  strictModeLabel: string;
  templateUsedLabel: string;
  templateValues: Record<string, string>;
  verificationLabel: string;
  versionLabel: string;
  warningBadgeLabel: string;
  warningBody: string;
  warningTitle: (count: number) => string;
};

const COPY: Record<MainChatReportCardLanguage, MainChatReportCardCopy> = {
  en: {
    additionalReportsLabel: "Additional generated reports",
    cashBasisDisclaimer:
      "Disclaimer: this report is generated from bank-statement cash-basis data. It is not a formal accrual annual statement and still requires receivables, payables, depreciation, inventory, and closing adjustments.",
    combinedReportTitleLabel: "financial reports",
    exportExcelLabel: "Excel",
    exportFailedLabel: "Export failed. Open the report detail page and try again.",
    exportPdfLabel: "Export PDF",
    errorBadgeLabel: "error",
    generatedArtifactLabel: "Artifact",
    generatedTitle: (period, reportTypeLabel) => `${period} ${reportTypeLabel} generated`,
    metricLabels: {
      closing_cash: { helper: "Bank cash after this period", label: "Closing cash" },
      expenses: { helper: "Operating expenses and exceptional items", label: "Expenses" },
      equity: { helper: "Owner equity snapshot", label: "Equity" },
      liabilities: { helper: "Liability snapshot", label: "Liabilities" },
      net_cash: { helper: "Cash movement in the period", label: "Net cash" },
      net_result: { helper: "Negative result is highlighted for review", label: "Net profit" },
      revenue: { helper: "From classified income transactions", label: "Revenue" },
      total_assets: { helper: "Asset snapshot in the report", label: "Total assets" },
    },
    openDetailLabel: "Report details",
    periodFallback: "Selected period",
    reportTypeLabels: {
      bilan: "Balance Sheet",
      cash_flow: "Cash Flow Statement",
      pnl: "P&L · Compte de résultat",
    },
    reportTypeTitleLabels: {
      bilan: "balance sheet report",
      cash_flow: "cash flow report",
      pnl: "profit and loss report",
    },
    sourceModeLabel: "Route",
    sourceModeValues: {
      bank_statement_transactions: "Cash-basis transactions",
      cash_basis: "Cash basis",
      ledger_account_balances: "Ledger account balances",
    },
    verificationStatusValues: {
      fail: "FAIL",
      pass: "PASS",
      pending: "PENDING",
      warn: "WARN",
    },
    strictModeLabel: "Strict mode",
    templateUsedLabel: "Template",
    templateValues: {
      abrege: "abrégé",
      base: "base",
      direct: "direct",
    },
    verificationLabel: "Verification",
    versionLabel: "version",
    warningBadgeLabel: "warning",
    warningBody:
      "Results are visible, but unclassified transactions, missing invoices, or cash route differences cannot be treated as a no-risk conclusion.",
    warningTitle: (count) => `${count} warning${count === 1 ? "" : "s"} need finance review`,
  },
  zh: {
    additionalReportsLabel: "同时生成的其他报表",
    cashBasisDisclaimer:
      "免责声明：该报表基于银行流水生成，属于现金基础口径，不等同于正式权责发生制年报；正式报表仍需要应收应付、折旧摊销、存货盘点等调整。",
    combinedReportTitleLabel: "财务报表",
    exportExcelLabel: "Excel",
    exportFailedLabel: "导出失败，请打开报表详情页重试。",
    exportPdfLabel: "导出PDF",
    errorBadgeLabel: "错误",
    generatedArtifactLabel: "报表对象",
    generatedTitle: (period, reportTypeLabel) => `${period}${reportTypeLabel}已生成`,
    metricLabels: {
      closing_cash: { helper: "", label: "期末现金" },
      expenses: { helper: "含经营费用与异常项", label: "费用" },
      equity: { helper: "", label: "权益" },
      liabilities: { helper: "", label: "负债" },
      net_cash: { helper: "", label: "现金净变动" },
      net_result: { helper: "", label: "净利润" },
      revenue: { helper: "来自已分类收入流水", label: "收入" },
      total_assets: { helper: "", label: "总资产" },
    },
    openDetailLabel: "报表详情",
    periodFallback: "所选期间",
    reportTypeLabels: {
      bilan: "资产负债表",
      cash_flow: "现金流量表",
      pnl: "利润表",
    },
    reportTypeTitleLabels: {
      bilan: "资产负债表",
      cash_flow: "现金流量表",
      pnl: "利润表",
    },
    sourceModeLabel: "口径",
    sourceModeValues: {
      bank_statement_transactions: "现金基础流水",
      cash_basis: "现金基础",
      ledger_account_balances: "总账科目余额",
    },
    verificationStatusValues: {
      fail: "失败",
      pass: "通过",
      pending: "待校验",
      warn: "需复核",
    },
    strictModeLabel: "严格模式",
    templateUsedLabel: "模板",
    templateValues: {
      abrege: "简化版",
      base: "标准版",
      direct: "直接法",
    },
    verificationLabel: "校验",
    versionLabel: "版本",
    warningBadgeLabel: "风险",
    warningBody:
      "结果可查看，但未分类流水、缺少发票或现金口径差异不能被包装成无风险结论。",
    warningTitle: (count) => `有 ${count} 条风险需要财务复核`,
  },
};
const METRIC_KEYS: MainChatReportMetricKey[] = [
  "closing_cash",
  "expenses",
  "equity",
  "liabilities",
  "net_cash",
  "net_result",
  "revenue",
  "total_assets",
];
const STRING_COPY_KEYS = [
  "additionalReportsLabel",
  "cashBasisDisclaimer",
  "combinedReportTitleLabel",
  "exportExcelLabel",
  "exportFailedLabel",
  "exportPdfLabel",
  "errorBadgeLabel",
  "generatedArtifactLabel",
  "openDetailLabel",
  "periodFallback",
  "sourceModeLabel",
  "strictModeLabel",
  "templateUsedLabel",
  "verificationLabel",
  "versionLabel",
  "warningBadgeLabel",
  "warningBody",
] as const;
const DICTIONARY_COPY_KEYS = [
  "reportTypeLabels",
  "reportTypeTitleLabels",
  "sourceModeValues",
  "templateValues",
  "verificationStatusValues",
] as const;
const LONG_COPY_MIN_LENGTHS = {
  cashBasisDisclaimer: 90,
  warningBody: 60,
} as const;

const CHINESE_CHARACTER_PATTERN = /[\u3400-\u9fff]/;
const EXPLICIT_ENGLISH_PATTERNS = [
  /英文版|英语版|用英文|以英文|英文(?:展示|显示|输出|回复|报表|版本)?|英语(?:展示|显示|输出|回复|报表|版本)?/gi,
  /\bin\s+english\b|\benglish\s+version\b/gi,
];
const EXPLICIT_CHINESE_PATTERNS = [
  /中文版|用中文|以中文|中文(?:展示|显示|输出|回复|报表|版本)?/gi,
  /\bin\s+chinese\b|\bchinese\s+version\b/gi,
];

export function getMainChatReportCardCopy(
  language: MainChatReportCardLanguage,
  customCopy?: MainChatReportCardCopy | null,
) {
  return customCopy ?? COPY[language];
}

export function buildMainChatReportCardCopyFromModel(rawCopy: unknown) {
  // AI 编辑注释：模型 copy 只在后端判定“目标报表语言没有本地 i18n 字典”时进入这里。
  // 前端按白名单读取短文案，并合并到英文结构化兜底上；金额、日期、状态和下载文件名
  // 仍走代码格式化，不能让模型自由改业务字段或导出行为。
  const raw = readObject(rawCopy);
  if (!raw) {
    return null;
  }

  const base = COPY.en;
  const next: MainChatReportCardCopy = {
    ...base,
    metricLabels: { ...base.metricLabels },
    reportTypeLabels: { ...base.reportTypeLabels },
    reportTypeTitleLabels: { ...base.reportTypeTitleLabels },
    sourceModeValues: { ...base.sourceModeValues },
    templateValues: { ...base.templateValues },
    verificationStatusValues: { ...base.verificationStatusValues },
  };

  for (const key of STRING_COPY_KEYS) {
    const value = readText(raw[key]);
    if (value && isCompleteModelStringCopy(key, value)) {
      next[key] = value;
    }
  }

  for (const key of DICTIONARY_COPY_KEYS) {
    next[key] = mergeDictionary(next[key], readObject(raw[key]));
  }

  next.metricLabels = mergeMetricLabels(next.metricLabels, readObject(raw.metricLabels));

  const warningTitleTemplate = readText(raw.warningTitleTemplate);
  if (warningTitleTemplate) {
    next.warningTitle = (count) => warningTitleTemplate.replaceAll("{count}", String(count));
  }

  const generatedTitleTemplate = readText(raw.generatedTitleTemplate);
  if (generatedTitleTemplate) {
    next.generatedTitle = (period, reportTypeLabel) =>
      generatedTitleTemplate
        .replaceAll("{period}", period)
        .replaceAll("{reportType}", reportTypeLabel);
  }

  return next;
}

export function resolveMainChatReportCardLanguage(
  userMessageText: string | null | undefined,
): MainChatReportCardLanguage {
  // AI 编辑注释：报表卡片语言跟随“触发本次报表生成的用户消息”，而不是 workspace
  // 全局 locale。显式语言要求优先级最高，例如中文句子里出现“英文版”时必须输出英文卡片。
  // 这里仅做展示语言判定，不改变后端 generate_report 参数，也不参与报表可信状态判断。
  const text = userMessageText?.trim();
  if (!text) {
    return "en";
  }

  const latestEnglishDirective = findLastDirectiveIndex(text, EXPLICIT_ENGLISH_PATTERNS);
  const latestChineseDirective = findLastDirectiveIndex(text, EXPLICIT_CHINESE_PATTERNS);
  if (latestEnglishDirective >= 0 || latestChineseDirective >= 0) {
    return latestEnglishDirective > latestChineseDirective ? "en" : "zh";
  }

  return CHINESE_CHARACTER_PATTERN.test(text) ? "zh" : "en";
}

export function formatMainChatReportDictionaryValue(
  value: string | null | undefined,
  dictionary: Record<string, string>,
) {
  // AI 编辑注释：后端 preview 里的 template/source mode 仍是机器稳定值，
  // 前端只做逐项翻译和兜底格式化，不能把这些显示文案回写成新的业务口径。
  if (!value) {
    return "—";
  }

  return value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean)
    .map((item) => dictionary[normalizeDictionaryKey(item)] ?? formatFallbackValue(item))
    .join(" · ");
}

export function formatMainChatReportStatusValue(
  value: string | null | undefined,
  dictionary: Record<string, string>,
) {
  if (!value) {
    return "—";
  }

  const normalized = value.trim();
  return dictionary[normalizeDictionaryKey(normalized)] ?? normalized;
}

function findLastDirectiveIndex(text: string, patterns: RegExp[]) {
  let latestIndex = -1;
  for (const pattern of patterns) {
    pattern.lastIndex = 0;
    for (const match of text.matchAll(pattern)) {
      latestIndex = Math.max(latestIndex, match.index ?? -1);
    }
  }
  return latestIndex;
}

function normalizeDictionaryKey(value: string) {
  return value.trim().toLowerCase().replaceAll("-", "_").replace(/\s+/g, "_");
}

function formatFallbackValue(value: string) {
  return value.replaceAll("_", " ").replaceAll("-", " ");
}

function isCompleteModelStringCopy(key: (typeof STRING_COPY_KEYS)[number], value: string) {
  // AI 编辑注释：warningBody 和 cashBasisDisclaimer 是风险披露长文案。
  // 旧模型 payload 可能只给“请检查数据”“现金基础”这种短摘要；这里按最小长度
  // 拦截这类不完整翻译，宁可回到完整英文兜底，也不能把风险说明展示成几个词。
  const minLength = LONG_COPY_MIN_LENGTHS[key as keyof typeof LONG_COPY_MIN_LENGTHS];
  return minLength === undefined || value.length >= minLength;
}

function mergeDictionary(base: Record<string, string>, raw: Record<string, unknown> | null) {
  if (!raw) {
    return base;
  }
  const next = { ...base };
  for (const [key, value] of Object.entries(raw)) {
    const text = readText(value);
    if (text) {
      next[key] = text;
    }
  }
  return next;
}

function mergeMetricLabels(
  base: Partial<Record<MainChatReportMetricKey, MetricCopy>>,
  raw: Record<string, unknown> | null,
) {
  if (!raw) {
    return base;
  }
  const next = { ...base };
  for (const key of METRIC_KEYS) {
    const item = readObject(raw[key]);
    if (!item) {
      continue;
    }
    const current = next[key] ?? { helper: "", label: formatFallbackValue(key) };
    const label = readText(item.label);
    const helper = readText(item.helper);
    next[key] = {
      helper: helper ?? current.helper,
      label: label ?? current.label,
    };
  }
  return next;
}

function readObject(value: unknown) {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return null;
  }
  return value as Record<string, unknown>;
}

function readText(value: unknown) {
  if (typeof value !== "string") {
    return null;
  }
  const normalized = value.trim();
  return normalized ? normalized : null;
}
