import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("report detail download contract", () => {
  it("downloads formal report exports through authenticated blob requests instead of naked links", () => {
    const detailPageSource = readProjectFile("src/app/app/artifacts/reports/[id]/page.tsx");
    const detailHeaderSource = readProjectFile("src/components/workspace/report-detail-header.tsx");
    const reportsApiSource = readProjectFile("src/lib/reports-api.ts");

    expect(detailPageSource).toContain("downloadReportExportFile");
    expect(detailPageSource).toContain("prepareReportExportNow");
    expect(detailPageSource).toContain("hasReportExportFileDownloadUrl(file)");
    expect(detailPageSource).toContain("downloadBlobAsFile");
    expect(detailHeaderSource).toContain("onDownload={onDownloadExport}");
    expect(detailHeaderSource).toContain("onDownload(file)");
    expect(detailHeaderSource).not.toContain('target="_blank"');
    expect(reportsApiSource).toContain("requestBlob(resolveReportExportDownloadUrl(file.download_url))");
    expect(reportsApiSource).toContain("buildApiUrl(downloadUrl)");
  });

  it("keeps report list export buttons on the authenticated blob download path", () => {
    const reportsPageSource = readProjectFile("src/app/app/artifacts/reports/page.tsx");
    const reportsListCardSource = readProjectFile("src/components/workspace/reports-list-card.tsx");

    expect(reportsPageSource).toContain("downloadReportExportFile");
    expect(reportsPageSource).toContain("prepareReportExportNow");
    expect(reportsPageSource).toContain("hasReportExportFileDownloadUrl(file)");
    expect(reportsPageSource).toContain("onDownloadExport={handleDownloadExport}");
    expect(reportsPageSource).toContain('t("currentPageRows", { count: visibleItems.length })');
    expect(reportsListCardSource).toContain("onDownload(artifact, file)");
    expect(reportsListCardSource).not.toContain("countInclusiveDataDays");
    expect(reportsListCardSource).not.toContain('target="_blank"');
  });
});
