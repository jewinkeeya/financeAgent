import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("reports list page structure", () => {
  it("keeps a fixed reports shell and renders the approvals-like table actions", () => {
    const source = readProjectFile("src/app/app/artifacts/reports/page.tsx");

    // AI 编辑注释：Reports 列表页一进入就看到固定标题、Tabs 和真实列表；
    // 生成入口已从右上角移除，下面表格继续由后端分页查询结果驱动。
    expect(source).toContain('import { ReportsListRow } from "@/components/workspace/reports-list-card";');
    expect(source).toContain('import { ArtifactCatalogHeader } from "@/components/workspace/artifact-catalog-header";');
    expect(source).toContain('import { Button, ConfirmationDialog } from "@keeya/ui";');
    expect(source).not.toContain('import { ReportsSelectionPanel } from "@/components/workspace/reports-selection-panel";');
    expect(source).not.toContain("isFilterPanelOpen");
    expect(source).not.toContain('t("filterButton")');
    expect(source).toContain('const REPORT_CATALOG_FILTERS: ReportCatalogFilter[] = ["all", "pnl", "cash_flow", "bilan"];');
    expect(source).toContain("DEFAULT_REPORTS_PAGE_SIZE");
    expect(source).toContain("handleCatalogFilterChange");
    expect(source).toContain('t("filterPnl")');
    expect(source).toContain('t("filterCashFlow")');
    expect(source).toContain('t("pageSummary"');
    expect(source).toContain('t("currentPageRows", { count: visibleItems.length })');
    expect(source).toContain('t("noMoreReports")');
    expect(source).toContain("paginationNotice");
    expect(source).toContain("aria-disabled={listQuery.page >= totalPages}");
    expect(source).toContain("readPaginationButtonClassName");
    expect(source).not.toContain("formatDataDaysLabel");
    expect(source).toContain('variant={isActive ? "toolbarActive" : "toolbar"}');
    expect(source).toContain('variant="toolbarAction"');
    expect(source).toContain('title={t("pageEyebrow")}');
    expect(source).not.toContain("buildFinalizedReportRequest");
    expect(source).not.toContain("generateReportArtifact");
    expect(source).toContain("<table");
    expect(source).toContain('t("tableReport")');
    expect(source).toContain('t("tableStatus")');
    expect(source).toContain('t("tablePeriod")');
    expect(source).toContain('t("tableMetrics")');
    expect(source).toContain('t("tableAction")');
    expect(source).toContain("archiveReportArtifact");
    expect(source).toContain("pendingArchiveArtifact");
    expect(source).toContain('deleteConfirmTitle');
    expect(source).toContain('onDownloadExport={handleDownloadExport}');
  });
});
