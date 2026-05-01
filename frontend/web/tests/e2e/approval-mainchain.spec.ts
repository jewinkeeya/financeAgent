import { test, expect } from "@playwright/test";

import {
  approveTicketToApproved,
  attachVoucherInMainChat,
  captureStep,
  expectApiOk,
  newApiContext,
  newRolePage,
  openAppPage,
  registerVitestPlaceholderForPlaywrightSuite,
  sendMainChatMessage,
  submitApprovalCardFromMainChat,
  voucherFiles,
} from "./setup";

const isVitestPlaceholder = await registerVitestPlaceholderForPlaywrightSuite(
  "approval OCR upload to approved smoke",
);

if (!isVitestPlaceholder) {
  test.describe("approval OCR upload to approved smoke", () => {
  test("employee uploads a voucher, submits the draft, and approvers reach approved", async ({
    browser,
  }, testInfo) => {
    const employee = await newRolePage(browser, "employee", testInfo);
    try {
      await openAppPage(employee.page, "/app/chat");
      await expect(employee.page.getByTestId("copilot-chat")).toBeVisible();
      const approvalCards = employee.page.locator(".keeya-main-chat-approval-submit-card");
      const previousCardCount = await approvalCards.count();

      await attachVoucherInMainChat(employee.page, voucherFiles.passPdf);
      await captureStep(employee.page, testInfo, "employee uploaded voucher");
      await sendMainChatMessage(
        employee.page,
        "Create a Playwright E2E approval smoke reimbursement draft for this invoice.",
      );

      // 中文注释：Main Chat 历史里可能已有 Review 夹具卡片。
      // 这里等待新增卡片数量增加，再固定断言最后一张卡，避免旧历史干扰主链 smoke。
      await expect
        .poll(async () => approvalCards.count(), { timeout: 45_000 })
        .toBeGreaterThan(previousCardCount);
      const latestCard = approvalCards.last();
      // AI 编辑注释：Playwright runtime 会随测试夹具语言落到英文或中文；
      // 这里验证的是“证据处理区来自正式审批卡”，不应把发布门禁绑定到单一 locale。
      await expect(latestCard.getByText(/凭证处理结果|Evidence processing results/i)).toBeVisible();
      await expect(latestCard.getByText(/已识别|Recognized|Review/i)).toBeVisible({
        timeout: 45_000,
      });
      await expect(latestCard.getByText(/^approved$/i)).toHaveCount(0);
      await expect(latestCard).not.toContainText("source_file_id");
      await captureStep(employee.page, testInfo, "main chat ocr result");

      const submitted = await submitApprovalCardFromMainChat(employee.page);
      expect(submitted.ticket.status).toMatch(/pending_/);
      const ticketId = submitted.ticket.id;
      const employeeApi = await newApiContext("employee");
      try {
        const detailResponse = await employeeApi.get(`/api/approvals/${ticketId}`);
        await expectApiOk(detailResponse);
        const detail = (await detailResponse.json()) as {
          ticket: {
            evidence_source_file_ids?: string[] | null;
            source_doc_id?: string | null;
            status: string;
          };
        };
        expect(detail.ticket.status).toMatch(/pending_/);
        for (const evidenceId of [
          ...(detail.ticket.evidence_source_file_ids ?? []),
          detail.ticket.source_doc_id,
        ].filter(Boolean)) {
          await expect(latestCard).not.toContainText(String(evidenceId));
        }
      } finally {
        await employeeApi.dispose();
      }
      await expect(
        latestCard.getByText(/待部门负责人审批|待财务审批|Pending department review|Pending finance review/i),
      ).toBeVisible({ timeout: 15_000 });
      const repeatSubmitButton = latestCard.getByRole("button", {
        name: /提交审批|Submit approval|Soumettre l'approbation/i,
      });
      if ((await repeatSubmitButton.count()) > 0) {
        await expect(repeatSubmitButton.first()).toBeDisabled();
      } else {
        expect(await repeatSubmitButton.count()).toBe(0);
      }
      await captureStep(employee.page, testInfo, "employee submitted draft");

      const departmentHead = await newRolePage(browser, "departmentHead", testInfo);
      try {
        await openAppPage(departmentHead.page, "/app/pending");
        await expect(departmentHead.page.getByRole("heading", { name: /Pending Queue/i })).toBeVisible();
        await captureStep(departmentHead.page, testInfo, "department pending queue");

        const departmentApi = await newApiContext("departmentHead");
        try {
          const detailResponse = await departmentApi.get(`/api/approvals/${ticketId}`);
          await expectApiOk(detailResponse);
          const detail = (await detailResponse.json()) as {
            ticket: { current_node?: string | null; status: string };
          };
          expect(detail.ticket.status).toBe("pending_department_head");
          expect(detail.ticket.current_node).toBe("department_review");
        } finally {
          await departmentApi.dispose();
        }
        await openAppPage(departmentHead.page, `/app/approvals/${ticketId}`);
        await expect(departmentHead.page.getByText(/120\.00|120 EUR|department/i).first()).toBeVisible({
          timeout: 15_000,
        });
        await captureStep(departmentHead.page, testInfo, "department approval detail");
      } finally {
        await departmentHead.context.close();
      }

      const approved = await approveTicketToApproved(ticketId);
      // AI 编辑注释：审批主链在不同金额/节点下可能停在 `approved` 或立即归档为
      // `closed`；两者都只表示审批决策完成，下面仍单独断言没有资金/对账/posting 结果。
      expect(["approved", "closed"]).toContain(approved.ticket.status);

      const finance = await newRolePage(browser, "finance", testInfo);
      try {
        await openAppPage(finance.page, `/app/approvals/${ticketId}`);
        await expect(finance.page.getByText(/^(approved|closed)$/i).first()).toBeVisible({
          timeout: 15_000,
        });
        const financeApi = await newApiContext("finance");
        try {
          const approvedDetailResponse = await financeApi.get(`/api/approvals/${ticketId}`);
          await expectApiOk(approvedDetailResponse);
          const approvedDetail = (await approvedDetailResponse.json()) as {
            ticket: {
              manual_payment_ref?: string | null;
              matched_transaction_id?: string | null;
              reconciliation_status?: string | null;
              status: string;
            };
          };
          expect(["approved", "closed"]).toContain(approvedDetail.ticket.status);
          expect(approvedDetail.ticket.matched_transaction_id ?? null).toBeNull();
          expect(approvedDetail.ticket.manual_payment_ref ?? null).toBeNull();
          expect(["matched", "paid", "posted", "completed"]).not.toContain(
            String(approvedDetail.ticket.reconciliation_status ?? "").toLowerCase(),
          );
        } finally {
          await financeApi.dispose();
        }
        await captureStep(finance.page, testInfo, "finance approved detail");
      } finally {
        await finance.context.close();
      }
    } finally {
      await employee.context.close();
    }
  });
  });
}
