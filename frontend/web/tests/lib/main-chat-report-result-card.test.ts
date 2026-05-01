import { describe, expect, it } from "vitest";

import { buildMainChatReportResultEntry } from "../../src/lib/main-chat-report-result-card";
import {
  buildMainChatReportCardCopyFromModel,
  formatMainChatReportDictionaryValue,
  formatMainChatReportStatusValue,
  getMainChatReportCardCopy,
  resolveMainChatReportCardLanguage,
} from "../../src/lib/main-chat-report-result-card-copy";

describe("main chat report result adapter", () => {
  it("builds a structured report card entry from backend preview payload", () => {
    const entry = buildMainChatReportResultEntry(
      {
        preview: {
          disclaimer: "Cash basis only",
          errors: [],
          period_from: "2026-05-01",
          period_to: "2026-05-31",
          report_family: "operating",
          reports: [
            {
              artifact_id: "report_pnl_202605_v1",
              detail_url: "/app/artifacts/reports/report_pnl_202605_v1",
              export_count: 2,
              label: "利润表",
              net_income_minor: -631935,
              report_type: "pnl",
              revenue_minor: 78000,
              expense_minor: 709935,
              template_used: "abrege",
              verification_status: "WARN",
              version_no: 1,
            },
          ],
          source_mode: "ledger_account_balances",
          status: "completed",
          strict_mode: false,
          task_state: "succeeded",
          template_used: "abrege",
          verification_status: "WARN",
          warnings: [{ code: "incomplete_classifications", message: "7 warnings", severity: "warning" }],
        },
        reply_kind: "report_result",
      },
      { anchorMessageId: "msg_1", userMessageText: "我想查看2026-05月的利润报表" },
    );

    expect(entry).toMatchObject({
      anchorMessageId: "msg_1",
      disclaimer: "Cash basis only",
      displayLanguage: "zh",
      formatLocale: "zh-CN",
      periodFrom: "2026-05-01",
      periodTo: "2026-05-31",
      sourceMode: "ledger_account_balances",
      strictMode: false,
      templateUsed: "abrege",
      verificationStatus: "WARN",
      warnings: [{ code: "incomplete_classifications", message: "7 warnings", severity: "warning" }],
    });
    expect(entry?.reports[0]).toMatchObject({
      artifactId: "report_pnl_202605_v1",
      exportCount: 2,
      metrics: [
        { key: "revenue", tone: "positive", valueMinor: 78000 },
        { key: "expenses", tone: "warning", valueMinor: 709935 },
        { key: "net_result", tone: "negative", valueMinor: -631935 },
      ],
      versionNo: 1,
    });
  });

  it("follows user message language while allowing explicit language override", () => {
    expect(resolveMainChatReportCardLanguage("我想查看2026-05月的利润报表")).toBe("zh");
    expect(resolveMainChatReportCardLanguage("show me the May 2026 profit and loss report")).toBe("en");
    expect(resolveMainChatReportCardLanguage("请生成英文版的2026-05月利润表")).toBe("en");
    expect(resolveMainChatReportCardLanguage("generate a Chinese version for May 2026 P&L")).toBe("zh");
  });

  it("prefers backend report content language when available", () => {
    const entry = buildMainChatReportResultEntry(
      {
        preview: {
          period_from: "2026-05-01",
          period_to: "2026-05-31",
          report_content_language: "en",
          reports: [
            {
              artifact_id: "report_pnl_202605_v1",
              detail_url: "/app/artifacts/reports/report_pnl_202605_v1",
              report_type: "pnl",
            },
          ],
        },
        reply_kind: "report_result",
      },
      { anchorMessageId: "msg_backend_language", userMessageText: "我想查看2026-05月的利润报表" },
    );

    expect(entry?.displayLanguage).toBe("en");
    expect(entry?.formatLocale).toBe("en-US");
  });

  it("uses sanitized model copy only when backend report language has no local i18n", () => {
    const entry = buildMainChatReportResultEntry(
      {
        preview: {
          period_from: "2026-05-01",
          period_to: "2026-05-31",
          report_content_copy: {
            cashBasisDisclaimer:
              "Avertissement : ce rapport est généré à partir des données bancaires selon une méthode de trésorerie. Il ne constitue pas un état annuel officiel en comptabilité d'engagement et nécessite encore les ajustements liés aux créances, dettes, amortissements, stocks et écritures de clôture.",
            generatedTitleTemplate: "{period} {reportType} généré",
            metricLabels: {
              revenue: { helper: "Transactions de revenus classées", label: "Produits" },
            },
            openDetailLabel: "Détails du rapport",
            reportTypeLabels: { pnl: "Compte de résultat" },
            warningBody:
              "Les résultats sont visibles, mais les transactions non classées, les factures manquantes ou les écarts de rapprochement de trésorerie ne peuvent pas être considérés comme une conclusion sans risque.",
            warningTitleTemplate: "{count} avertissements à examiner",
          },
          report_content_language: "fr",
          reports: [
            {
              artifact_id: "report_pnl_202605_v1",
              detail_url: "/app/artifacts/reports/report_pnl_202605_v1",
              report_type: "pnl",
              revenue_minor: 78000,
            },
          ],
        },
        reply_kind: "report_result",
      },
      { anchorMessageId: "msg_backend_language_fr", userMessageText: "我想看2026-05的法文版财务报表" },
    );

    expect(entry?.displayLanguage).toBe("en");
    expect(entry?.formatLocale).toBe("fr");
    expect(entry?.customCopy?.openDetailLabel).toBe("Détails du rapport");
    expect(entry?.customCopy?.reportTypeLabels.pnl).toBe("Compte de résultat");
    expect(entry?.customCopy?.metricLabels.revenue?.label).toBe("Produits");
    expect(entry?.customCopy?.warningBody).toContain("transactions non classées");
    expect(entry?.customCopy?.cashBasisDisclaimer).toContain("comptabilité d'engagement");
    expect(entry?.customCopy?.warningTitle(3)).toBe("3 avertissements à examiner");
    expect(entry?.customCopy?.generatedTitle("May 2026", "Compte de résultat")).toBe(
      "May 2026 Compte de résultat généré",
    );
  });

  it("keeps Chinese card labels from repeating equivalent English terms", () => {
    const copy = getMainChatReportCardCopy("zh");

    expect(copy.combinedReportTitleLabel).toBe("财务报表");
    expect(copy.reportTypeLabels.pnl).toBe("利润表");
    expect(copy.metricLabels.revenue?.label).toBe("收入");
    expect(copy.metricLabels.revenue?.helper).toBe("来自已分类收入流水");
    expect(copy.metricLabels.expenses?.label).toBe("费用");
    expect(copy.metricLabels.expenses?.helper).toBe("含经营费用与异常项");
    expect(copy.metricLabels.net_result?.label).toBe("净利润");
    expect(copy.metricLabels.net_result?.helper).toBe("");
    expect(copy.openDetailLabel).toBe("报表详情");
    expect(copy.exportPdfLabel).toBe("导出PDF");
    expect(copy.exportExcelLabel).toBe("Excel");
    expect(formatMainChatReportStatusValue("WARN", copy.verificationStatusValues)).toBe("需复核");
    expect(formatMainChatReportDictionaryValue("abrege,direct", copy.templateValues)).toBe("简化版 · 直接法");
    expect(copy.warningTitle(7)).toBe("有 7 条风险需要财务复核");
  });

  it("ignores invalid model copy shapes and keeps deterministic copy safe", () => {
    const copy = buildMainChatReportCardCopyFromModel({
      cashBasisDisclaimer: "Basé sur la méthode de trésorerie",
      metricLabels: {
        revenue: { label: "Produits" },
      },
      openDetailLabel: "Détails",
      reportTypeLabels: ["not", "a", "dictionary"],
      warningBody: "Veuillez vérifier les données",
    });

    expect(copy?.openDetailLabel).toBe("Détails");
    expect(copy?.metricLabels.revenue?.label).toBe("Produits");
    expect(copy?.metricLabels.revenue?.helper).toBe("From classified income transactions");
    expect(copy?.reportTypeLabels.pnl).toBe("P&L · Compte de résultat");
    expect(copy?.warningBody).toContain("unclassified transactions");
    expect(copy?.cashBasisDisclaimer).toContain("not a formal accrual annual statement");
  });
});
