import { describe, expect, it } from "vitest";

import {
  buildInvoiceDetailRoute,
  resolveInvoiceDetailBackLink,
  readInvoiceDetailApprovalTicketId,
} from "@/lib/invoice-detail-navigation";

describe("invoice detail navigation", () => {
  it("builds an approval-origin invoice detail route with an explicit return target", () => {
    // AI 编辑注释：审批详情里的凭证证据卡不应只会“跳进发票详情”，
    // 还必须把当前审批详情地址一起带过去，保证用户查看完原件后能回到同一张审批单继续操作。
    expect(
      buildInvoiceDetailRoute("invoice_42", {
        kind: "approvals",
        returnTo: "/app/approvals/approval_42",
      }),
    ).toBe(
      "/app/artifacts/invoices/invoice_42?source=approvals&return_to=%2Fapp%2Fapprovals%2Fapproval_42&approval_ticket_id=approval_42",
    );
  });

  it("accepts role and draft approval return routes", () => {
    expect(
      buildInvoiceDetailRoute("invoice_42", {
        kind: "approvals",
        returnTo: "/app/approvals/employee/draft/approval_42",
      }),
    ).toBe(
      "/app/artifacts/invoices/invoice_42?source=approvals&return_to=%2Fapp%2Fapprovals%2Femployee%2Fdraft%2Fapproval_42&approval_ticket_id=approval_42",
    );
  });

  it("accepts Teams approval return routes for invoice evidence review", () => {
    // Teams 审批详情复用 Web 的发票详情页，return_to 白名单要允许回到 Teams surface。
    expect(
      buildInvoiceDetailRoute("invoice_42", {
        kind: "approvals",
        returnTo: "/teams/approvals/employee/draft/approval_42",
      }),
    ).toBe(
      "/app/artifacts/invoices/invoice_42?source=approvals&return_to=%2Fteams%2Fapprovals%2Femployee%2Fdraft%2Fapproval_42&approval_ticket_id=approval_42",
    );
  });

  it("extracts the approval ticket id used by invoice detail authorization", () => {
    const searchParams = new URLSearchParams(
      "source=approvals&return_to=%2Fapp%2Fapprovals%2Femployee%2Fdraft%2Fapproval_abc&approval_ticket_id=approval_abc",
    );

    expect(readInvoiceDetailApprovalTicketId(searchParams)).toBe("approval_abc");
  });

  it("builds a transaction-origin invoice detail route with an explicit return target", () => {
    expect(
      buildInvoiceDetailRoute("invoice_42", {
        kind: "transactions",
        returnTo: "/app/artifacts/transactions/txn_42",
      }),
    ).toBe(
      "/app/artifacts/invoices/invoice_42?source=transactions&return_to=%2Fapp%2Fartifacts%2Ftransactions%2Ftxn_42",
    );
  });

  it("falls back to the plain invoice detail route when the source return target is not allowed", () => {
    // AI 编辑注释：只有当前允许的对象详情页可以登记为回跳来源。
    // 非白名单路由或外部地址都必须被忽略，避免把回退入口变成任意跳转。
    expect(
      buildInvoiceDetailRoute("invoice_42", {
        kind: "approvals",
        returnTo: "https://evil.example/app/approvals/approval_42",
      }),
    ).toBe("/app/artifacts/invoices/invoice_42");
  });

  it("resolves a validated approval-origin back link from search params", () => {
    const backLink = resolveInvoiceDetailBackLink(
      new URLSearchParams("source=approvals&return_to=%2Fapp%2Fapprovals%2Fapproval_42"),
    );

    expect(backLink).toEqual({
      href: "/app/approvals/approval_42",
      source: "approvals",
    });
  });

  it("resolves a validated Teams approval-origin back link from search params", () => {
    const backLink = resolveInvoiceDetailBackLink(
      new URLSearchParams("source=approvals&return_to=%2Fteams%2Fapprovals%2Fdepartment_head%2Fapproval_42"),
    );

    expect(backLink).toEqual({
      href: "/teams/approvals/department_head/approval_42",
      source: "approvals",
    });
  });

  it("falls back to the invoice list when the encoded return target is not allowed", () => {
    const backLink = resolveInvoiceDetailBackLink(
      new URLSearchParams("source=approvals&return_to=%2Fapp%2Fdashboard"),
    );

    expect(backLink).toEqual({
      href: "/app/artifacts/invoices",
      source: "invoices",
    });
  });
});
