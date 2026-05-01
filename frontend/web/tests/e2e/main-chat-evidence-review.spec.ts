import { test, expect } from "@playwright/test";

import {
  captureStep,
  expectApiOk,
  newApiContext,
  newRolePage,
  openAppPage,
  readReviewTicketId,
  registerVitestPlaceholderForPlaywrightSuite,
  submitApprovalCard,
} from "./setup";

const isVitestPlaceholder = await registerVitestPlaceholderForPlaywrightSuite(
  "main chat evidence review smoke",
);

if (!isVitestPlaceholder) {
  test.describe("main chat evidence review smoke", () => {
  test("review dialog saves fields, preserves them on reopen, and unlocks submit", async ({
    browser,
  }, testInfo) => {
    const employee = await newRolePage(browser, "employee", testInfo);
    const ticketId = readReviewTicketId();
    try {
      await openAppPage(employee.page, "/app/chat");
      await expect(employee.page.getByTestId("copilot-chat")).toBeVisible();
      const card = employee.page
        .locator(".keeya-main-chat-approval-submit-card")
        .filter({ hasText: "review-failed-voucher.pdf" })
        .last();
      await expect(card).toBeVisible({ timeout: 20_000 });
      await expect(card.getByText("凭证处理结果")).toBeVisible();
      await expect(card.getByRole("button", { name: /提交审批|Soumettre l'approbation/i })).toBeDisabled();
      await expect(card.getByText("缺少金额")).toBeVisible();
      await captureStep(employee.page, testInfo, "review card before edit");

      await card.getByRole("button", { name: /^Review$/ }).click();
      const dialog = card.getByRole("dialog");
      await expect(dialog).toBeVisible();
      await dialog.getByLabel("商户 / 供应商").fill("Manual Supplier SAS");
      await dialog.getByLabel("发票号码").fill("MANUAL-2026-01");
      await dialog.getByLabel("日期").fill("2026-04-24");
      await dialog.getByLabel("含税金额").fill("191.45");
      await dialog.getByLabel("币种").fill("EUR");
      await captureStep(employee.page, testInfo, "review dialog edited");

      const reviewResponse = employee.page.waitForResponse(
        (response) =>
          response.url().includes(`/api/approvals/drafts/${ticketId}/evidence/`) &&
          response.url().endsWith("/review") &&
          response.request().method() === "POST",
        { timeout: 20_000 },
      );
      await dialog.getByRole("button", { name: /^Save$/ }).click();
      const response = await reviewResponse;
      expect(response.ok(), `${response.request().method()} ${response.url()}`).toBe(true);
      await expect(dialog).toBeHidden({ timeout: 15_000 });

      await expect(card.getByRole("button", { name: /提交审批|Soumettre l'approbation/i })).toBeEnabled({
        timeout: 15_000,
      });
      await expect(card.getByText("Manual Supplier SAS")).toBeVisible();
      await expect(card.getByText("191.45")).toBeVisible();
      const draftApi = await newApiContext("employee");
      try {
        const detailResponse = await draftApi.get(`/api/approvals/${ticketId}`);
        await expectApiOk(detailResponse);
        const detail = (await detailResponse.json()) as { ticket: { status: string } };
        expect(detail.ticket.status).toBe("draft");
      } finally {
        await draftApi.dispose();
      }
      await captureStep(employee.page, testInfo, "review card after save");

      await card.getByRole("button", { name: /^Review$/ }).click();
      const reopenedDialog = card.getByRole("dialog");
      await expect(reopenedDialog.getByLabel("商户 / 供应商")).toHaveValue("Manual Supplier SAS");
      await expect(reopenedDialog.getByLabel("发票号码")).toHaveValue("MANUAL-2026-01");
      await expect(reopenedDialog.getByLabel("含税金额")).toHaveValue("191.45");
      await captureStep(employee.page, testInfo, "review dialog reopened values");

      await reopenedDialog.getByRole("button", { name: /Close|Fermer|关闭/i }).click();
      await expect(reopenedDialog).toBeHidden();
      const submitted = await submitApprovalCard(card);
      expect(submitted.ticket.status).toMatch(/pending_/);
      await expect(card.getByText("已识别")).toBeVisible({ timeout: 15_000 });
      await expect(card.getByRole("button", { name: /^Review$/ })).toHaveCount(0);
      await expect(card.getByRole("button", { name: /提交审批|Soumettre l'approbation/i })).toHaveCount(0);
      await captureStep(employee.page, testInfo, "review card after submit");
    } finally {
      await employee.context.close();
    }
  });
  });
}
