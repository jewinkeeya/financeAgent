import { describe, expect, it } from "vitest";

import { buildApprovalDetailHref } from "@/lib/approval-routes";

describe("approval route helpers", () => {
  it("puts role and draft state in the route instead of the ticket id", () => {
    expect(buildApprovalDetailHref("approval_abc123", "employee", "draft")).toBe(
      "/app/approvals/employee/draft/approval_abc123",
    );
    expect(buildApprovalDetailHref("approval_abc123", "department_head", "pending_department_head")).toBe(
      "/app/approvals/department_head/approval_abc123",
    );
  });

  it("keeps ticket identity unchanged and only adds draft as a path segment", () => {
    expect(buildApprovalDetailHref("approval_c9ddbda18dd6fe475d21283b", "employee", "draft")).toBe(
      "/app/approvals/employee/draft/approval_c9ddbda18dd6fe475d21283b",
    );
  });

  it("allows Teams to reuse the same role and draft route semantics", () => {
    // 同一张审批单在 Web 和 Teams 里只换 surface 前缀；
    // role/draft 仍由路径表达，ticket id 不追加草稿前缀。
    expect(buildApprovalDetailHref("approval_abc123", "employee", "draft", "/teams/approvals")).toBe(
      "/teams/approvals/employee/draft/approval_abc123",
    );
  });
});
