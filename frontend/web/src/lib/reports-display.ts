import type { ReportArtifactContract, ReportGenerateRequestContract } from "@keeya/contracts";

export type ReportSectionRow = {
  bold: boolean;
  id: string;
  label: string;
  values: Array<number | null>;
};

export type ReportSectionCard = {
  columns: string[];
  id: string;
  rows: ReportSectionRow[];
  title: string;
};

export type ReportArtifactSummaryMetricKey = "revenue" | "expenses" | "net_result";

export type ReportArtifactSummaryMetric = {
  key: ReportArtifactSummaryMetricKey;
  valueMinor: number | null;
};

export type ReportCatalogMetricKey = ReportArtifactSummaryMetricKey | "total_assets" | "difference";

export type ReportCatalogMetric = {
  key: ReportCatalogMetricKey;
  tone: "neutral" | "positive" | "negative" | "warning";
  valueMinor: number | null;
};

export type ReportArtifactSummary = {
  exportFormats: string[];
  metrics: ReportArtifactSummaryMetric[];
  warningCount: number;
};

type UnknownRecord = Record<string, unknown>;

export function buildCurrentMonthReportRequest(referenceDate = new Date()): ReportGenerateRequestContract {
  // 报表页默认生成“当前月 operating/all”正式版本。
  // 后端默认 finalize=false 只返回预览结果，不会进入 Reports 列表；列表页的生成按钮
  // 必须显式传 finalize=true，才能完成“生成后立即展示在列表”的端到端体验。
  const year = referenceDate.getFullYear();
  const month = referenceDate.getMonth();
  return {
    finalize: true,
    period_from: toDateInputValue(new Date(year, month, 1)),
    period_to: toDateInputValue(new Date(year, month + 1, 0)),
    report_family: "operating",
    report_type: "all",
    requested_template: "auto",
    strict_mode: false,
  };
}

export function buildFinalizedReportRequest(referenceDate = new Date()): ReportGenerateRequestContract {
  // 包装方法：等效于先调用 buildCurrentMonthReportRequest(referenceDate)，
  // 再确保请求体携带 finalize=true。保留独立命名是为了让调用点直接表达“写入正式报表列表”的意图。
  return {
    ...buildCurrentMonthReportRequest(referenceDate),
    finalize: true,
  };
}

export function formatMinorCurrency(
  amountMinor: number | null | undefined,
  currency: string,
  locale: string,
) {
  if (amountMinor == null) {
    return "—";
  }
  return new Intl.NumberFormat(locale, {
    currency,
    style: "currency",
  }).format(amountMinor / 100);
}

export function formatReportLabel(value: string | null | undefined) {
  if (!value) {
    return "—";
  }
  return value.replaceAll("_", " ").replaceAll("-", " ");
}

export function buildReportArtifactSummary(artifact: ReportArtifactContract): ReportArtifactSummary {
  // AI 编辑注释：列表卡片、右侧摘要面板和 dashboard 报表入口需要共享同一套“关键指标摘要”，
  // 这里统一从已固化的 snapshot section cards 中抽取 revenue / expenses / net result，
  // 避免三个页面各自扫描 snapshot_json，导致字段判定和空态行为再次分叉。
  const metrics = readSummaryMetricValues(artifact);

  return {
    exportFormats: artifact.exports.map((file) => file.export_format),
    metrics: [
      { key: "revenue", valueMinor: metrics.get("revenue") ?? null },
      { key: "expenses", valueMinor: metrics.get("expenses") ?? null },
      { key: "net_result", valueMinor: metrics.get("net_result") ?? null },
    ],
    warningCount: artifact.warnings.length,
  };
}

export function buildReportCatalogMetrics(
  artifact: Pick<ReportArtifactContract, "report_type" | "snapshot_json">,
): ReportCatalogMetric[] {
  // AI 编辑注释：报表列表页需要更贴近业务浏览顺序的卡片摘要，
  // 所以这里按报表类型单独组织目录卡片指标，避免在 JSX 里散落 P&L / Bilan 的口径分支。
  if (artifact.report_type === "bilan") {
    return buildBilanCatalogMetrics(artifact);
  }

  const metrics = readSummaryMetricValues(artifact);
  return [
    { key: "revenue", tone: "positive", valueMinor: metrics.get("revenue") ?? null },
    { key: "expenses", tone: "warning", valueMinor: metrics.get("expenses") ?? null },
    {
      key: "net_result",
      tone: (metrics.get("net_result") ?? 0) < 0 ? "negative" : "positive",
      valueMinor: metrics.get("net_result") ?? null,
    },
  ].filter((metric): metric is ReportCatalogMetric => metric.valueMinor != null);
}

export function buildReportEmptyStateSummary(): ReportArtifactSummary {
  return {
    exportFormats: [],
    metrics: [],
    warningCount: 0,
  };
}

export function getReportVerificationTone(value: string | null | undefined) {
  if (value === "PASS") {
    return "success" as const;
  }
  if (value === "FAIL") {
    return "destructive" as const;
  }
  return "warning" as const;
}

export function buildReportSectionCards(artifact: Pick<ReportArtifactContract, "snapshot_json">) {
  // 报表详情页不能直接把 `snapshot_json` 当成任意 JSON 原样抛给用户，
  // 这里把后端已经固化的 sections 结构压成稳定卡片模型，保证前端只消费约定好的展示形状。
  const snapshot = asRecord(artifact.snapshot_json);
  const reports = asRecord(snapshot.reports);

  return [
    ...buildPnlCards(asRecord(reports.pnl)),
    ...buildBilanCards(asRecord(reports.bilan)),
    ...buildCashFlowCards(asRecord(reports.cash_flow)),
  ];
}

function buildBilanCatalogMetrics(artifact: Pick<ReportArtifactContract, "snapshot_json">): ReportCatalogMetric[] {
  const cards = buildReportSectionCards(artifact);
  const totalAssets = findFirstRowValue(cards, [
    "total general actif",
    "total actif",
  ]);
  const totalPassif = findFirstRowValue(cards, [
    "total general passif",
    "total passif",
  ]);
  const difference = totalAssets != null && totalPassif != null
    ? Math.abs(totalPassif - totalAssets)
    : null;

  return [
    { key: "total_assets", tone: "neutral", valueMinor: totalAssets },
    { key: "difference", tone: "warning", valueMinor: difference },
  ].filter((metric): metric is ReportCatalogMetric => metric.valueMinor != null);
}

function readSummaryMetricValues(artifact: Pick<ReportArtifactContract, "snapshot_json">) {
  const metrics = new Map<ReportArtifactSummaryMetricKey, number | null>();

  for (const card of buildReportSectionCards(artifact)) {
    for (const row of card.rows) {
      const normalizedLabel = normalizeReportLabel(row.label);

      if (!metrics.has("revenue") && normalizedLabel.includes("revenue")) {
        metrics.set("revenue", row.values[0] ?? null);
      }
      if (!metrics.has("expenses") && (normalizedLabel.includes("expense") || normalizedLabel.includes("charge"))) {
        metrics.set("expenses", row.values[0] ?? null);
      }
      if (
        !metrics.has("net_result")
        && (normalizedLabel.includes("net")
          || normalizedLabel.includes("benefice")
          || normalizedLabel.includes("perte")
          || normalizedLabel.includes("profit"))
      ) {
        metrics.set("net_result", row.values[0] ?? null);
      }
    }
  }

  return metrics;
}

function buildPnlCards(report: UnknownRecord) {
  const sections = asArray(report.sections)
    .map((section) => asRecord(section))
    .filter((section) => Object.keys(section).length > 0);
  return sections.map<ReportSectionCard>((section) => ({
    columns: ["amount"],
    id: asString(section.id, "pnl-section"),
    rows: asArray(section.lines)
      .map((line) => asRecord(line))
      .filter((line) => Object.keys(line).length > 0)
      .map((line) => ({
        bold: Boolean(line.bold),
        id: asString(line.id, "pnl-line"),
        label: asString(line.label, "—"),
        values: [asNumber(line.value_minor)],
      })),
    title: asString(section.label, "P&L"),
  }));
}

function buildBilanCards(report: UnknownRecord) {
  const actifCards = asArray(report.actif_sections)
    .map((section) => asRecord(section))
    .filter((section) => Object.keys(section).length > 0)
    .map<ReportSectionCard>((section) => ({
      columns: ["brut", "amort", "net"],
      id: asString(section.id, "bilan-actif-section"),
      rows: asArray(section.lines)
        .map((line) => asRecord(line))
        .filter((line) => Object.keys(line).length > 0)
        .map((line) => ({
          bold: String(line.line_type) === "subtotal",
          id: asString(line.id, "bilan-actif-line"),
          label: asString(line.label, "—"),
          values: [
            asNumber(line.brut_minor),
            asNumber(line.amort_minor),
            asNumber(line.net_minor),
          ],
        })),
      title: asString(section.label, "Actif"),
    }));
  const passifCards = asArray(report.passif_sections)
    .map((section) => asRecord(section))
    .filter((section) => Object.keys(section).length > 0)
    .map<ReportSectionCard>((section) => ({
      columns: ["amount"],
      id: asString(section.id, "bilan-passif-section"),
      rows: asArray(section.lines)
        .map((line) => asRecord(line))
        .filter((line) => Object.keys(line).length > 0)
        .map((line) => ({
          bold: String(line.line_type) === "subtotal",
          id: asString(line.id, "bilan-passif-line"),
          label: asString(line.label, "—"),
          values: [asNumber(line.value_minor)],
        })),
      title: asString(section.label, "Passif"),
    }));
  return [...actifCards, ...passifCards];
}

function buildCashFlowCards(report: UnknownRecord) {
  const sections = asArray(report.sections)
    .map((section) => asRecord(section))
    .filter((section) => Object.keys(section).length > 0);
  if (!sections.length) {
    return [];
  }
  return [
    {
      columns: ["amount"],
      id: "cash-flow",
      rows: sections.map((section) => ({
        bold: false,
        id: asString(section.id, "cash-flow-line"),
        label: asString(section.label, "—"),
        values: [asNumber(section.value_minor)],
      })),
      title: "Cash flow",
    } satisfies ReportSectionCard,
  ];
}

function asArray(value: unknown) {
  return Array.isArray(value) ? value : [];
}

function asNumber(value: unknown) {
  return typeof value === "number" ? value : null;
}

function asRecord(value: unknown): UnknownRecord {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as UnknownRecord)
    : {};
}

function asString(value: unknown, fallback: string) {
  return typeof value === "string" && value.trim() ? value : fallback;
}

function findFirstRowValue(cards: ReportSectionCard[], candidates: string[]) {
  for (const card of cards) {
    for (const row of card.rows) {
      const normalizedLabel = normalizeReportLabel(row.label);
      if (candidates.some((candidate) => normalizedLabel.includes(candidate))) {
        const preferredValue = row.values[row.values.length - 1];
        return preferredValue ?? row.values[0] ?? null;
      }
    }
  }
  return null;
}

function normalizeReportLabel(value: string) {
  return value
    .normalize("NFD")
    .replaceAll(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

function toDateInputValue(value: Date) {
  const year = value.getFullYear();
  const month = String(value.getMonth() + 1).padStart(2, "0");
  const day = String(value.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}
