import { test, expect } from "@playwright/test";

import {
  captureStep,
  expectApiOk,
  newApiContext,
  newRolePage,
  openAppPage,
  registerVitestPlaceholderForPlaywrightSuite,
  statusFixtureJobIds,
} from "./setup";

const isVitestPlaceholder = await registerVitestPlaceholderForPlaywrightSuite(
  "voucher OCR status smoke",
);

if (!isVitestPlaceholder) {
  test.describe("voucher OCR status smoke", () => {
  test("shows PASS, WARN, and FAIL voucher OCR surfaces with aligned reason copy", async ({
    browser,
  }, testInfo) => {
    const finance = await newRolePage(browser, "finance", testInfo);
    try {
      await openAppPage(finance.page, `/app/tasks/${statusFixtureJobIds.pass}?ref_type=job`);
      await expect(finance.page.getByText("PASS voucher OCR identified all required fields.")).toBeVisible();
      await expect(
        finance.page.getByRole("heading", { level: 1, name: "Voucher fields confirmed" }),
      ).toBeVisible();
      await expect(finance.page.getByText("E2E PASS Supplier")).toBeVisible();
      await captureStep(finance.page, testInfo, "ocr pass detail");

      await openAppPage(finance.page, "/app/pending");
      await expect(finance.page.getByText("WARN voucher OCR needs legal element review.")).toBeVisible();
      await expect(
        finance.page.getByText(
          "Legal invoice elements need finance review. - Contact finance before using this voucher.",
        ),
      ).toBeVisible();
      await captureStep(finance.page, testInfo, "ocr warn pending list");

      await openAppPage(finance.page, `/app/tasks/${statusFixtureJobIds.warn}?ref_type=job`);
      await expect(
        finance.page.getByRole("heading", { level: 1, name: "Voucher fields need confirmation" }),
      ).toBeVisible();
      await expect(finance.page.getByText("E2E WARN Supplier")).toBeVisible();
      await expect(finance.page.getByText("Legal elements need review")).toBeVisible();
      await captureStep(finance.page, testInfo, "ocr warn detail");

      await openAppPage(finance.page, `/app/tasks/${statusFixtureJobIds.fail}?ref_type=job`);
      await expect(
        finance.page.getByRole("heading", {
          level: 1,
          name: "FAIL voucher OCR found inconsistent amounts.",
        }),
      ).toBeVisible();
      await expect(finance.page.getByText("FAIL").first()).toBeVisible();
      await expect(finance.page.getByText("AMOUNT_INCONSISTENCY_FAIL")).toHaveCount(0);
      const taskApi = await newApiContext("finance");
      try {
        const failTaskResponse = await taskApi.get(`/tasks/inbox/${statusFixtureJobIds.fail}`);
        await expectApiOk(failTaskResponse);
        const failTask = await failTaskResponse.json();
        expect(JSON.stringify(failTask)).toContain("AMOUNT_INCONSISTENCY_FAIL");
      } finally {
        await taskApi.dispose();
      }
      await expect(finance.page.getByRole("heading", { name: /^Pending$/ })).toHaveCount(0);
      await expect(finance.page.getByRole("heading", { name: "Voucher fields confirmed" })).toHaveCount(0);
      await captureStep(finance.page, testInfo, "ocr fail detail");
    } finally {
      await finance.context.close();
    }
  });
  });
}
