import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("approval list page source contract", () => {
  it("uses the routed approval read model instead of the task inbox queue projection", () => {
    expect(existsSync(`${projectRoot}src/app/app/approvals/page.tsx`)).toBe(true);

    const pageSource = readProjectFile("src/app/app/approvals/page.tsx");
    const approvalApiSource = readProjectFile("src/lib/approval-api.ts");
    const routerSource = readProjectFile("src/router/app-router.tsx");
    const scaffoldRoutes = readProjectFile("src/lib/scaffold-routes.ts");

    expect(routerSource).toContain('const ApprovalListPage = lazy(() => import("@/app/app/approvals/page"));');
    expect(routerSource).toContain('<Route element={<ApprovalListPage />} path="approvals" />');
    expect(pageSource).toContain("fetchApprovalTickets");
    expect(approvalApiSource).toContain("fetchApprovalTickets");
    expect(approvalApiSource).toContain("ApprovalListScope");
    expect(approvalApiSource).toContain('scope: "all"');
    expect(pageSource).toContain('scope: "action_required",');
    expect(pageSource).toContain('value: "all"');
    expect(pageSource).not.toContain('value: "draft"');
    expect(pageSource).toContain('value: "action_required"');
    expect(pageSource).toContain('value: "submitted_by_me"');
    expect(pageSource).toContain('value: "reviewed_by_me"');
    expect(pageSource).toContain("Created by me");
    // AI 编辑注释：Approvals 是工作入口时默认应该先看待我处理。
    // `All` 保留给回看全量审批单，但不能继续作为首屏默认筛选。
    expect(pageSource.indexOf('value: "action_required"')).toBeLessThan(pageSource.indexOf('value: "all"'));
    expect(pageSource).toContain('useTranslations("approvalsList")');
    expect(pageSource).toContain("buildApprovalDetailHref(ticket.id, currentRole, ticket.status, approvalDetailBasePath)");
    expect(pageSource).toContain("`${approvalDetailBasePath}/${encodeURIComponent(item.ticket.id)}`");
    expect(pageSource).toContain("renderApprovalListSkeleton(t)");
    expect(pageSource).toContain("ApprovalListEmptyTable");
    expect(pageSource).toContain("colSpan={6}");
    expect(pageSource).toContain("min-h-[360px]");
    expect(pageSource).toContain("text-center");
    expect(pageSource).toContain("SKELETON_BLOCK_CLASS_NAME");
    expect(pageSource).toContain('t("table.approval")');
    expect(pageSource).toContain('t("table.applicant")');
    expect(pageSource).toContain('t("table.purpose")');
    expect(pageSource).toContain("item.title");
    expect(pageSource).toContain("item.applicant_label");
    expect(pageSource).toContain("item.purpose");
    expect(pageSource).toContain("formatIsoDateTime(item.updated_at, locale)");
    expect(pageSource).toContain("inline-flex items-center font-extrabold");
    expect(pageSource).not.toContain('t("table.title")');
    expect(pageSource).not.toContain('t("table.type")');
    expect(pageSource).not.toContain('t("table.time")');
    expect(pageSource).not.toContain("item.requires_action ? \"default\" : \"outline\"");
    expect(pageSource).not.toContain('type="search"');
    expect(pageSource).not.toContain("searchPlaceholder");
    expect(pageSource).not.toContain("buildRelationLabels");
    expect(pageSource).not.toContain("materials.summary");
    expect(pageSource).not.toContain("pagination.pageSummary");
    expect(pageSource).not.toContain("table.materialsAndRisks");
    expect(pageSource).not.toContain("table.relation");
    expect(pageSource).not.toContain("fetchTaskInbox");
    expect(pageSource).not.toContain("buildPendingInboxRows");
    expect(pageSource).not.toContain("filterPendingInboxDisplayItems");
    expect(pageSource).not.toContain("workspace-demo-data");
    expect(scaffoldRoutes).toContain('path: "/app/approvals"');
  });
});
