import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { APPROVAL_DETAIL_ACTIONS, buildApprovalDetailPath } from "../../src/lib/approval-api";
import { buildTaskInboxListPath } from "../../src/lib/tasks-api";
import type { TaskInboxItem } from "../../src/lib/tasks-api";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

function listSourceFiles(root: string): string[] {
  if (!existsSync(root)) {
    return [];
  }
  const entries = readdirSync(root);
  return entries.flatMap((entry) => {
    const path = join(root, entry);
    if (statSync(path).isDirectory()) {
      return listSourceFiles(path);
    }
    return /\.(ts|tsx)$/.test(path) ? [path] : [];
  });
}

describe("approval/tasks api canonical sources", () => {
  it("exports canonical approval and task APIs from the requested files", () => {
    expect(buildApprovalDetailPath("approval_demo_1")).toBe("/api/approvals/approval_demo_1");
    expect(APPROVAL_DETAIL_ACTIONS.map((action) => action.backendActionType)).toEqual([
      "approval.approve",
      "approval.reject",
      "approval.request_more_info",
    ]);
    expect(buildTaskInboxListPath("teams")).toBe("/tasks/inbox?surface=teams");

    const sample = {
      action_expires_at: null,
      action_round: null,
      action_state: "actionable",
      action_token: null,
      business_context: "Team lunch reimbursement",
      business_ref_id: "approval_ticket_1",
      business_ref_type: "approval_ticket",
      business_title: "ACME SAS",
      blocker_surface: null,
      deeplink_url: null,
      deadline_at: null,
      display_summary: "Approval requires action.",
      is_latest_message: true,
      item_id: "notification_1",
      item_ref_type: "notification",
      job_id: "job_1",
      job_state: "requires_user_action",
      job_type: "approval",
      job_version: 1,
      latest_deeplink_url: null,
      latest_job_id: null,
      latest_message: null,
      latest_notification_id: null,
      message_status: "sent",
      message_version: 1,
      next_action: "approval.approve",
      ocr_candidate: null,
      reason_code: null,
      reason_message: null,
      recommended_action: null,
      requested_message_version: null,
      required_actor_ref: "user_owner_1",
      required_actor_role: "owner",
      source_file_id: null,
      stale_reason: null,
      submitted_at: "2030-04-16T12:00:00Z",
      submitter_label: "employee@example.com",
      verification_status: "PASS",
      work_item_id: null,
      work_item_state: null,
    } satisfies TaskInboxItem;
    expect(sample.job_type).toBe("approval");
  });

  it("keeps legacy lib files as compatibility shims instead of second contract sources", () => {
    expect(readProjectFile("src/lib/approvals-api.ts")).toMatch(
      /export\s+\*\s+from\s+["']\.\/approval-api["'];/,
    );
    expect(readProjectFile("src/lib/task-inbox-api.ts")).toMatch(
      /export\s+\*\s+from\s+["']\.\/tasks-api["'];/,
    );
    expect(readProjectFile("src/lib/task-inbox-types.ts")).toMatch(
      /export\s+type\s+\{[^}]*TaskInboxItem/s,
    );
    expect(readProjectFile("src/lib/task-inbox-types.ts")).toContain('from "./tasks-api"');
  });

  it("blocks app and teams surfaces from importing old task/approval API shims", () => {
    const checkedRoots = [
      `${projectRoot}src/app/app`,
      `${projectRoot}src/app/teams`,
      `${projectRoot}../desktop/src/app`,
    ];
    const files = checkedRoots.flatMap(listSourceFiles);
    const offendingImports = files.flatMap((path) => {
      const source = readFileSync(path, "utf8");
      if (
        source.includes("@/lib/approvals-api") ||
        source.includes("@/lib/task-inbox-api") ||
        source.includes("@/lib/task-inbox-types")
      ) {
        return [relative(projectRoot, path)];
      }
      return [];
    });

    expect(offendingImports).toEqual([]);
  });

  it("keeps teams tasks on the shared inbox page with a teams surface", () => {
    const teamsTasksSource = readProjectFile("src/app/teams/tasks/page.tsx");
    const pendingSource = readProjectFile("src/app/app/pending/page.tsx");

    // AI 编辑注释：两个路由可以共用底层 inbox 页面，但 surface 必须按宿主分别传入；
    // 否则 Teams 端会拿着 desktop surface 请求 `/tasks/inbox`，被后端拒绝。
    expect(teamsTasksSource).toContain("TaskInboxPage");
    expect(teamsTasksSource).toContain('surface="teams"');
    expect(pendingSource).toContain("TaskInboxPage");
    expect(pendingSource).toContain('surface="desktop"');
    expect(teamsTasksSource).not.toContain('export { default } from "@/app/app/pending/page";');
    expect(teamsTasksSource).not.toContain('export { default } from "@/app/teams/approvals/page";');
  });

  it("blocks forked approval/task interfaces in app and teams source trees", () => {
    const checkedRoots = [
      `${projectRoot}src/app/app`,
      `${projectRoot}src/app/teams`,
      `${projectRoot}../desktop/src/app`,
    ];
    const files = checkedRoots.flatMap(listSourceFiles);
    const duplicateContracts = files.flatMap((path) => {
      const source = readFileSync(path, "utf8");
      // 中文注释：这里守护的是页面目录里“重新声明契约”的行为，不能把
      // `import { type TaskInboxItem }` 这种从 canonical API 读取类型的合法用法误报。
      const duplicates = [
        /(?:^|\n)\s*(?:export\s+)?(?:type|interface)\s+ApprovalAction\b/,
        /(?:^|\n)\s*(?:export\s+)?(?:type|interface)\s+TaskRecord\b/,
        /(?:^|\n)\s*(?:export\s+)?(?:type|interface)\s+TaskInboxItem\b/,
      ].filter((pattern) => pattern.test(source));
      return duplicates.length > 0 ? [relative(projectRoot, path)] : [];
    });

    expect(duplicateContracts).toEqual([]);
  });
});
