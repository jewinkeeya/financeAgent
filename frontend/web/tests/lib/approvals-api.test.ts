import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import {
  APPROVAL_DETAIL_ACTIONS,
  buildApprovalApprovePath,
  buildApprovalClosePath,
  buildApprovalDetailPath,
  buildApprovalDraftDeletePath,
  buildApprovalDraftEvidenceReviewPath,
  buildApprovalDraftSavePath,
  buildApprovalDraftSubmitPath,
  buildApprovalRejectPath,
  buildApprovalReturnTargetOptions,
  buildApprovalReturnPath,
  buildApprovalSupplementPath,
  getApprovalDetailActions,
} from "../../src/lib/approvals-api";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("approvals api adapter", () => {
  it("builds detail and action paths against the real approvals backend", () => {
    // 审批详情页要想真正放开 approve/reject/return/close，
    // 必须先把每个动作的 canonical API path 固定下来，避免按钮写到错误路由。
    expect(buildApprovalDetailPath("approval_demo_1")).toBe("/api/approvals/approval_demo_1");
    expect(buildApprovalApprovePath("approval_demo_1")).toBe("/api/approvals/approval_demo_1/approve");
    expect(buildApprovalRejectPath("approval_demo_1")).toBe("/api/approvals/approval_demo_1/reject");
    expect(buildApprovalReturnPath("approval_demo_1")).toBe("/api/approvals/approval_demo_1/return");
    expect(buildApprovalSupplementPath("approval_demo_1")).toBe("/api/approvals/approval_demo_1/supplement");
    expect(buildApprovalClosePath("approval_demo_1")).toBe("/api/approvals/approval_demo_1/close");
    expect(buildApprovalDetailPath("approval_abc123")).toBe(
      "/api/approvals/approval_abc123",
    );
    expect(buildApprovalDraftSubmitPath("approval_abc123")).toBe(
      "/api/approvals/drafts/approval_abc123/submit",
    );
    expect(buildApprovalDraftSavePath("approval_abc123")).toBe(
      "/api/approvals/drafts/approval_abc123/save",
    );
    expect(buildApprovalDraftDeletePath("approval_abc123")).toBe(
      "/api/approvals/drafts/approval_abc123/delete",
    );
    expect(buildApprovalDraftEvidenceReviewPath("approval_abc123", "file invoice/1")).toBe(
      "/api/approvals/drafts/approval_abc123/evidence/file%20invoice%2F1/review",
    );
  });

  it("exports one canonical approval detail action order for all surfaces", () => {
    // 三端审批详情的按钮顺序和动作命名必须来自同一 API 层定义，
    // 不能让 Web/Teams/Desktop 各自手写 approve/reject/return。
    expect(APPROVAL_DETAIL_ACTIONS.map((action) => action.id)).toEqual([
      "approve",
      "reject",
      "return",
    ]);
    expect(APPROVAL_DETAIL_ACTIONS.map((action) => action.backendActionType)).toEqual([
      "approval.approve",
      "approval.reject",
      "approval.request_more_info",
    ]);
  });

  it("filters approval detail actions from backend workflow context only", () => {
    const detail = {
      workflow_context: {
        action_token_valid: true,
        available_actions: ["approval.request_more_info", "approval.reject"],
      },
    } as unknown as Parameters<typeof getApprovalDetailActions>[0];

    expect(getApprovalDetailActions(detail).map((action) => action.id)).toEqual([
      "reject",
      "return",
    ]);
  });

  it("only exposes department return target after department review has actually passed", () => {
    const detail = {
      action_logs: [
        {
          action: "approval.approve",
          node_code: "department_review",
        },
      ],
      ticket: {
        current_node: "finance_review",
      },
    } as unknown as Parameters<typeof buildApprovalReturnTargetOptions>[0];

    expect(buildApprovalReturnTargetOptions(detail)).toEqual([
      { labelKey: "returnTargetApplicant", value: "applicant_supplement" },
      { labelKey: "returnTargetDepartmentReview", value: "department_review" },
    ]);
  });

  it("hides approval detail actions when backend marks token invalid", () => {
    const detail = {
      workflow_context: {
        action_token_valid: false,
        available_actions: ["approval.approve", "approval.reject"],
      },
    } as unknown as Parameters<typeof getApprovalDetailActions>[0];

    expect(getApprovalDetailActions(detail)).toEqual([]);
  });

  it("keeps approval detail access on requestJson helpers instead of demo fixtures", () => {
    // 审批详情页是 PRD16 当前最大的前端缺口之一，
    // 这个测试专门防止页面表面改了，但底层仍偷偷引用 workspace-demo-data。
    const source = readProjectFile("src/lib/approval-api.ts");

    expect(source).toContain("requestJson");
    expect(source).not.toContain("workspace-demo-data");
  });
});
