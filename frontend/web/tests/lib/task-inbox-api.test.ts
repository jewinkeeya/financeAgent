import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { buildTaskInboxDetailPath, buildTaskInboxListPath } from "../../src/lib/tasks-api";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("task inbox api adapter", () => {
  it("builds the backend list and detail paths from the real Task Inbox API", () => {
    expect(buildTaskInboxListPath({ surface: "desktop" })).toBe("/tasks/inbox?surface=desktop");
    expect(
      buildTaskInboxListPath({
        assigneeScope: "assigned_to_me",
        jobType: "invoice_ocr",
        page: 2,
        pageSize: 20,
        search: "Alpha invoice",
        surface: "teams",
      }),
    ).toBe(
      "/tasks/inbox?surface=teams&page=2&page_size=20&job_type=invoice_ocr"
        + "&assignee_scope=assigned_to_me&search=Alpha+invoice",
    );
    expect(
      buildTaskInboxDetailPath("notif-1", {
        messageVersion: 2,
        refType: "notification",
        surface: "teams",
      }),
    ).toBe("/tasks/inbox/notif-1?surface=teams&ref_type=notification&message_version=2");
  });

  it("does not keep a demo adapter switch on the Task Inbox request path", () => {
    const source = readProjectFile("src/lib/tasks-api.ts");

    // 任务真相源必须固定走后端 Inbox API，不能因为环境变量或 fallback
    // 静默切回 demo adapter，否则交付环境里会再次出现“侧边有任务但后端没有”的假象。
    expect(source).not.toContain("VITE_KEEYA_TASK_INBOX_ADAPTER");
    expect(source).not.toContain("shouldUseTaskInboxDemoAdapter");
    expect(source).not.toContain("fetchDemoTaskInbox");
    expect(source).not.toContain("fetchDemoTaskInboxItem");
    expect(source).not.toContain("workspace-demo-data");
  });

  it("keeps workspace Approvals badge on real Pending and approval action sources", () => {
    const shellSource = readProjectFile("src/components/workspace/workspace-shell.tsx");
    const detailSource = readProjectFile("src/app/app/tasks/[id]/page.tsx");
    const inboxPageSource = readProjectFile("src/components/workspace/task-inbox-page.tsx");
    const dashboardSource = readProjectFile("src/app/app/dashboard/page.tsx");
    const summarySource = readProjectFile("src/lib/task-inbox-summary.ts");

    expect(shellSource).toContain('fetchTaskInbox("desktop")');
    expect(shellSource).toContain("fetchApprovalTickets");
    expect(shellSource).toContain('scope: "action_required"');
    expect(shellSource).toContain("pageSize: 1");
    expect(shellSource).toContain("nextDisplayCount + nextApprovalActionRequiredCount");
    expect(shellSource).toContain("TASK_INBOX_BADGE_REFRESH_INTERVAL_MS");
    expect(shellSource).toContain("startTaskInboxAutoRefresh");
    expect(shellSource).not.toContain("}, [pathname]);");
    expect(shellSource).toContain("TASK_INBOX_REFRESH_EVENT");
    expect(shellSource).not.toContain("summary.urgentWorkItems");
    expect(summarySource).toContain("dispatchTaskInboxRefresh");
    expect(detailSource).toContain("dispatchTaskInboxRefresh()");
    expect(inboxPageSource).toContain("TASK_INBOX_PAGE_REFRESH_INTERVAL_MS");
    expect(inboxPageSource).toContain("startTaskInboxAutoRefresh");
    expect(inboxPageSource).toContain("dispatchTaskInboxRefresh(buildTaskInboxRefreshPayload(response.items))");
    expect(dashboardSource).toContain("dispatchTaskInboxRefresh()");
    expect(detailSource).toContain("detail.ocrCandidate.hintKey");
    expect(detailSource).toContain("field.statusKey");
    expect(detailSource).not.toContain('t("ocrCandidate.hint")');
  });
});
