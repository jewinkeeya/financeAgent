import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("report detail page structure", () => {
  it("renders the detail workspace through dedicated header, sidebar, and section table components", () => {
    const source = readProjectFile("src/app/app/artifacts/reports/[id]/page.tsx");

    // 详情页需要稳定拆成“头部 / 表格主区 / 审阅侧栏”三块。
    // 这个 source guard 用来防止后续重构回退成把所有结构重新内联回 page 文件。
    expect(source).toContain('import { ReportDetailHeader } from "@/components/workspace/report-detail-header";');
    expect(source).toContain('import { ReportDetailSidebar } from "@/components/workspace/report-detail-sidebar";');
    expect(source).toContain('import { ReportSectionTable } from "@/components/workspace/report-section-table";');
  });

  it("does not block first paint on supplemental sidebar requests", () => {
    const source = readProjectFile("src/app/app/artifacts/reports/[id]/page.tsx");

    // AI 编辑注释：详情页首屏必须先展示正式 artifact 快照。
    // export metadata / owner review checklist 属于侧栏增强信息，不能再被 Promise.all 绑住首屏。
    expect(source).toContain("Promise.allSettled");
    expect(source).toContain("const detailResponse = await fetchReportDetail(artifactId);");
    expect(source).toContain("setArtifact(detailResponse.artifact);");
    expect(source).not.toContain("const [detailResponse, exportResponse, nextOwnerReviewChecklist] = await Promise.all");
  });

  it("keeps report section tables from stretching to match a tall review sidebar", () => {
    const source = readProjectFile("src/app/app/artifacts/reports/[id]/page.tsx");

    // AI 编辑注释：报表详情页右侧告警列可能比左侧表格列高很多。
    // 这里守护顶部对齐和内容起始排列，避免 CSS Grid（Cascading Style Sheets Grid Layout，层叠样式表网格布局）默认 stretch 把左侧每个 section 撑出大面积空白。
    expect(source).toContain("grid items-start gap-4");
    expect(source).toContain("grid content-start gap-4");
  });
});
