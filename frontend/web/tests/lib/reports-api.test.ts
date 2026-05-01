import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import {
  archiveReportArtifact,
  buildReportArchivePath,
  buildReportDetailPath,
  buildReportExportFileDownloadPath,
  buildReportExportMetadataPath,
  buildReportExportPrepareNowPath,
  buildReportGeneratePath,
  buildReportOwnerReviewChecklistPath,
  buildReportsListPath,
  hasReportExportFileDownloadUrl,
} from "../../src/lib/reports-api";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("reports api adapter", () => {
  it("builds api-prefixed list, detail, export-metadata, and generate-report paths from the real backend contract", () => {
    // 后端 reporting router 统一挂在 `/api/reports` 下；
    // 这里显式守护列表、详情、导出元数据和生成接口的 URL 协议，避免页面再次退回
    // 到根路径 `/reports` 并触发 404。
    expect(buildReportsListPath()).toBe("/api/reports?page=1&page_size=15");
    expect(buildReportsListPath({ page: 2, pageSize: 15, reportType: "cash_flow" })).toBe(
      "/api/reports?page=2&page_size=15&report_type=cash_flow",
    );
    expect(buildReportDetailPath("report_all_2026-01_v1")).toBe("/api/reports/report_all_2026-01_v1");
    expect(buildReportArchivePath("report_all_2026-01_v1")).toBe("/api/reports/report_all_2026-01_v1");
    expect(buildReportExportMetadataPath("report_all_2026-01_v1")).toBe(
      "/api/reports/report_all_2026-01_v1/export",
    );
    expect(buildReportExportFileDownloadPath("report_all_2026-01_v1", "export_pdf_1")).toBe(
      "/api/reports/report_all_2026-01_v1/export/files/export_pdf_1",
    );
    expect(buildReportExportPrepareNowPath("report_all_2026-01_v1")).toBe(
      "/api/reports/report_all_2026-01_v1/export/prepare-now",
    );
    expect(buildReportOwnerReviewChecklistPath("report_all_2026-01_v1")).toBe(
      "/api/reports/report_all_2026-01_v1/owner-review-checklist",
    );
    expect(
      buildReportGeneratePath({
        report_type: "all",
        requested_template: "auto",
        report_family: "operating",
        strict_mode: false,
        period_from: "2026-01-01",
        period_to: "2026-01-31",
      }),
    ).toBe("/api/reports/generate");
    expect(typeof archiveReportArtifact).toBe("function");
  });

  it("keeps reporting access inside dedicated api helpers instead of workspace demo data", () => {
    // 这里直接读 helper 源码，是为了阻断“页面换成真接口，但 helper 里仍夹着 demo 适配层”的回归。
    const source = readProjectFile("src/lib/reports-api.ts");

    expect(source).toContain("requestJson");
    expect(source).toContain("requestBlob");
    expect(source).toContain("archiveReportArtifact");
    expect(source).toContain("prepareReportExportNow");
    expect(source).toContain('method: "DELETE"');
    expect(source).toContain('method: "POST"');
    expect(source).not.toContain("workspace-demo-data");
  });

  it("recognizes only concrete report export file urls as directly downloadable", () => {
    // 旧 artifact 可能把 `/export?format=pdf` 当成下载 URL。
    // 这里守护前端只直接下载 `/export/files/{export_id}`，其他情况必须先 prepare-now。
    expect(
      hasReportExportFileDownloadUrl({
        export_id: "export_pdf_1",
        export_format: "pdf",
        file_name: "report.pdf",
        mime_type: "application/pdf",
        storage_key: "reports/report.pdf",
        download_url: "/api/reports/report_all_2026-01_v1/export/files/export_pdf_1",
      }),
    ).toBe(true);
    expect(
      hasReportExportFileDownloadUrl({
        export_id: "preview_export_pdf_1",
        export_format: "pdf",
        file_name: "preview.pdf",
        mime_type: "application/pdf",
        storage_key: "preview.pdf",
        download_url: "/api/reports/preview/preview_report/export/files/preview_export_pdf_1",
      }),
    ).toBe(true);
    expect(
      hasReportExportFileDownloadUrl({
        export_id: "legacy_pdf",
        export_format: "pdf",
        file_name: "legacy.pdf",
        mime_type: "application/pdf",
        storage_key: "artifacts/reports/legacy.pdf",
        download_url: "/api/reports/report_all_2026-01_v1/export?format=pdf",
      }),
    ).toBe(false);
    expect(
      hasReportExportFileDownloadUrl({
        export_id: "empty_pdf",
        export_format: "pdf",
        file_name: "empty.pdf",
        mime_type: "application/pdf",
        storage_key: null,
        download_url: null,
      }),
    ).toBe(false);
  });
});
