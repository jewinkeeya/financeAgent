import {
  buildMainChatReportCardCopyFromModel,
  resolveMainChatReportCardLanguage,
  type MainChatReportCardCopy,
} from "@/lib/main-chat-report-result-card-copy";

export type MainChatReportMetricKey =
  | "closing_cash"
  | "expenses"
  | "equity"
  | "liabilities"
  | "net_cash"
  | "net_result"
  | "revenue"
  | "total_assets";

export type MainChatReportMetric = {
  key: MainChatReportMetricKey;
  tone: "negative" | "neutral" | "positive" | "warning";
  valueMinor: number | null;
};

export type MainChatReportIssue = {
  code: string;
  message: string;
  severity: string;
};

export type MainChatReportResultItem = {
  artifactId: string;
  detailUrl: string;
  exportCount: number;
  label: string;
  metrics: MainChatReportMetric[];
  reportType: string;
  templateUsed: string | null;
  verificationStatus: string | null;
  versionNo: number | null;
};

export type MainChatReportResultEntry = {
  anchorMessageId: string;
  customCopy: MainChatReportCardCopy | null;
  disclaimer: string | null;
  displayLanguage: "en" | "zh";
  errors: MainChatReportIssue[];
  formatLocale: string;
  periodFrom: string | null;
  periodTo: string | null;
  reportFamily: string | null;
  reports: MainChatReportResultItem[];
  sourceMode: string | null;
  status: string | null;
  strictMode: boolean | null;
  taskState: string | null;
  templateUsed: string | null;
  verificationStatus: string | null;
  warnings: MainChatReportIssue[];
};

const METRIC_FIELDS: Array<{
  field: string;
  key: MainChatReportMetricKey;
  tone: (value: number | null) => MainChatReportMetric["tone"];
}> = [
  { field: "revenue_minor", key: "revenue", tone: () => "positive" },
  { field: "expense_minor", key: "expenses", tone: () => "warning" },
  {
    field: "net_income_minor",
    key: "net_result",
    tone: (value) => ((value ?? 0) < 0 ? "negative" : "positive"),
  },
  { field: "assets_minor", key: "total_assets", tone: () => "neutral" },
  { field: "liabilities_minor", key: "liabilities", tone: () => "warning" },
  { field: "equity_minor", key: "equity", tone: () => "positive" },
  {
    field: "net_cash_minor",
    key: "net_cash",
    tone: (value) => ((value ?? 0) < 0 ? "negative" : "positive"),
  },
  { field: "closing_cash_minor", key: "closing_cash", tone: () => "neutral" },
];

export function buildMainChatReportResultEntry(
  rawResult: unknown,
  options: { anchorMessageId: string | null | undefined; userMessageText?: string | null },
): MainChatReportResultEntry | null {
  const result = readObject(rawResult);
  const preview = readObject(result?.preview);
  if (!result || !preview || options.anchorMessageId === null || options.anchorMessageId === undefined) {
    return null;
  }
  if (readText(result.reply_kind) !== "report_result") {
    return null;
  }

  const reports = readArray(preview.reports).flatMap((item) => {
    const report = readObject(item);
    const artifactId = readText(report?.artifact_id);
    const detailUrl = readText(report?.detail_url);
    if (!artifactId || !detailUrl || !detailUrl.startsWith("/app/artifacts/reports/")) {
      return [];
    }

    // AI 编辑注释：Main Chat 的结构化报表卡片只消费后端 preview.reports
    // 中的正式 artifact id、详情路由和金额摘要；它不读取聊天正文，也不把
    // 自然语言回复反解析成业务状态。
    return [
      {
        artifactId,
        detailUrl,
        exportCount: readNumber(report?.export_count) ?? 0,
        label: readText(report?.label) ?? artifactId,
        metrics: buildReportMetrics(report),
        reportType: readText(report?.report_type) ?? "",
        templateUsed: readText(report?.template_used),
        verificationStatus: readText(report?.verification_status),
        versionNo: readNumber(report?.version_no),
      },
    ];
  });

  if (reports.length === 0) {
    return null;
  }
  const backendReportLanguage = readText(preview.report_content_language);
  const builtinReportLanguage = readReportCardLanguage(backendReportLanguage);
  const customCopy =
    builtinReportLanguage === null && backendReportLanguage
      ? buildMainChatReportCardCopyFromModel(preview.report_content_copy)
      : null;
  const displayLanguage =
    builtinReportLanguage ??
    (customCopy ? "en" : null) ??
    resolveMainChatReportCardLanguage(options.userMessageText);

  return {
    anchorMessageId: options.anchorMessageId,
    customCopy,
    disclaimer: readText(preview.disclaimer),
    // AI 编辑注释：后端会随 report_result 明确给出报表内容语言。en/zh 命中本地
    // i18n 字典时直接使用；其他语言只在后端带回模型 copy 时展示翻译标签，日期和
    // 金额仍由 Intl 按语言码格式化。历史消息缺字段时继续按用户消息推断，保证旧记录可展示。
    displayLanguage,
    errors: readIssues(preview.errors),
    formatLocale: readReportFormatLocale(backendReportLanguage, displayLanguage),
    periodFrom: readText(preview.period_from),
    periodTo: readText(preview.period_to),
    reportFamily: readText(preview.report_family),
    reports,
    sourceMode: readText(preview.source_mode),
    status: readText(preview.status),
    strictMode: readBoolean(preview.strict_mode),
    taskState: readText(preview.task_state),
    templateUsed: readText(preview.template_used),
    verificationStatus: readText(preview.verification_status),
    warnings: readIssues(preview.warnings),
  };
}

function buildReportMetrics(report: Record<string, unknown> | null): MainChatReportMetric[] {
  if (!report) {
    return [];
  }

  // AI 编辑注释：金额摘要只读取 renderer 写入的 *_minor 字段，单位固定为“分”。
  // 浏览器只负责格式化展示，不能在这里重新汇总报表行或推导缺失金额。
  return METRIC_FIELDS.flatMap((metric) => {
    const valueMinor = readNumber(report[metric.field]);
    if (valueMinor == null) {
      return [];
    }
    return [
      {
        key: metric.key,
        tone: metric.tone(valueMinor),
        valueMinor,
      },
    ];
  });
}

function readIssues(value: unknown): MainChatReportIssue[] {
  return readArray(value).flatMap((item) => {
    const issue = readObject(item);
    if (!issue) {
      return [];
    }
    const message = readText(issue.message);
    if (!message) {
      return [];
    }
    return [
      {
        code: readText(issue.code) ?? "warning",
        message,
        severity: readText(issue.severity) ?? "warning",
      },
    ];
  });
}

function readObject(value: unknown) {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return null;
  }
  return value as Record<string, unknown>;
}

function readArray(value: unknown) {
  return Array.isArray(value) ? value : [];
}

function readBoolean(value: unknown) {
  if (typeof value === "boolean") {
    return value;
  }
  return null;
}

function readNumber(value: unknown) {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value;
  }
  return null;
}

function readText(value: unknown) {
  if (typeof value !== "string") {
    return null;
  }
  const normalized = value.trim();
  return normalized ? normalized : null;
}

function readReportCardLanguage(value: unknown) {
  const normalized = readText(value);
  return normalized === "en" || normalized === "zh" ? normalized : null;
}

function readReportFormatLocale(value: unknown, displayLanguage: "en" | "zh") {
  // AI 编辑注释：日期和金额属于结构化格式化，不交给模型自由拼字符串。
  // 后端若识别出 fr/de/es 等合法语言码，前端交给 Intl 做本地化；无法识别时才按
  // 当前内置展示语言回落，避免模型 copy 影响货币、日期和数值语义。
  const normalized = readText(value)?.toLowerCase().replaceAll("_", "-");
  if (normalized === "zh") {
    return "zh-CN";
  }
  if (normalized === "en") {
    return "en-US";
  }
  if (normalized && /^[a-z]{2}(?:-[a-z]{2})?$/.test(normalized)) {
    return normalized;
  }
  return displayLanguage === "zh" ? "zh-CN" : "en-US";
}
