import { describe, expect, it } from "vitest";

import {
  buildCurrentMonthReportRequest,
  buildFinalizedReportRequest,
  buildReportArtifactSummary,
  buildReportCatalogMetrics,
  buildReportEmptyStateSummary,
  buildReportSectionCards,
} from "../../src/lib/reports-display";

describe("reports display adapter", () => {
  it("builds the current-month report request around the active month", () => {
    expect(buildCurrentMonthReportRequest(new Date("2026-04-20T08:00:00.000Z"))).toEqual({
      finalize: true,
      period_from: "2026-04-01",
      period_to: "2026-04-30",
      report_family: "operating",
      report_type: "all",
      requested_template: "auto",
      strict_mode: false,
    });
    expect(buildFinalizedReportRequest(new Date("2026-04-20T08:00:00.000Z")).finalize).toBe(true);
  });

  it("builds a stable artifact summary for workspace cards and side panels", () => {
    const summary = buildReportArtifactSummary({
      company_id: "company-demo",
      disclaimer: "Cash basis only",
      errors: [],
      exports: [
        {
          export_format: "pdf",
          export_id: "exp-1",
          file_name: "report.pdf",
          mime_type: "application/pdf",
        },
        {
          export_format: "xlsx",
          export_id: "exp-2",
          file_name: "report.xlsx",
          mime_type: "application/vnd.ms-excel",
        },
      ],
      generated_at: "2026-04-20T08:10:00.000Z",
      id: "rpt-1",
      is_finalized: true,
      period_from: "2026-01-01",
      period_key: "2026-01",
      period_to: "2026-01-31",
      report_family: "operating",
      report_type: "pnl",
      requested_template: "auto",
      snapshot_json: {
        reports: {
          pnl: {
            sections: [
              {
                id: "operating",
                label: "Operating",
                lines: [
                  { id: "revenue", label: "Revenue", value_minor: 3750000 },
                  { id: "expenses", label: "Expenses", value_minor: 2230000 },
                  { bold: true, id: "net_profit", label: "Net result", value_minor: 1520000 },
                ],
              },
            ],
          },
        },
      },
      source_mode: "classified_transactions",
      source_version: "src-v1",
      strict_mode: false,
      template_used: "abrege",
      trace_refs: [],
      trace_version: 1,
      verification_status: "WARN",
      version_no: 3,
      warnings: [{ code: "w1", message: "warning", severity: "warning" }],
    });

    expect(summary).toEqual({
      exportFormats: ["pdf", "xlsx"],
      metrics: [
        { key: "revenue", valueMinor: 3750000 },
        { key: "expenses", valueMinor: 2230000 },
        { key: "net_result", valueMinor: 1520000 },
      ],
      warningCount: 1,
    });
  });

  it("builds report section cards without exposing raw snapshot structure", () => {
    const cards = buildReportSectionCards({
      snapshot_json: {
        reports: {
          pnl: {
            sections: [
              {
                id: "operating",
                label: "Operating",
                lines: [{ id: "revenue", label: "Revenue", value_minor: 1200 }],
              },
            ],
          },
        },
      },
    });

    expect(cards).toHaveLength(1);
    expect(cards[0]).toMatchObject({
      id: "operating",
      rows: [{ id: "revenue", label: "Revenue", values: [1200] }],
      title: "Operating",
    });
  });

  it("builds bilan-specific catalog metrics for the stacked reports list cards", () => {
    const metrics = buildReportCatalogMetrics({
      report_type: "bilan",
      snapshot_json: {
        reports: {
          bilan: {
            actif_sections: [
              {
                id: "actif",
                label: "Actif",
                lines: [
                  { id: "total_general_actif", label: "TOTAL GENERAL ACTIF", line_type: "subtotal", net_minor: 29215700 },
                ],
              },
            ],
            passif_sections: [
              {
                id: "passif",
                label: "Passif",
                lines: [
                  { id: "total_general_passif", label: "TOTAL GENERAL PASSIF", line_type: "subtotal", value_minor: 30973100 },
                ],
              },
            ],
          },
        },
      },
    });

    expect(metrics).toEqual([
      { key: "total_assets", tone: "neutral", valueMinor: 29215700 },
      { key: "difference", tone: "warning", valueMinor: 1757400 },
    ]);
  });

  it("returns a workspace-safe empty summary when no artifact is selected", () => {
    expect(buildReportEmptyStateSummary()).toEqual({
      exportFormats: [],
      metrics: [],
      warningCount: 0,
    });
  });
});
