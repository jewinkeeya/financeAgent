import { expect, request as playwrightRequest, type APIRequestContext, type APIResponse, type Browser, type Locator, type Page, type Response, type TestInfo } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

import { e2eUsers, type E2ERole } from "./fixtures/users";

const webRoot = path.resolve(process.cwd());
const repoRoot = path.resolve(webRoot, "../..");

export const apiBaseURL =
  process.env.VITE_KEEYA_API_BASE_URL?.trim() || "http://127.0.0.1:18080";
export const webBaseURL =
  process.env.PLAYWRIGHT_BASE_URL?.trim() || "http://127.0.0.1:4173";
export const runtimeDir =
  process.env.KEEYA_E2E_RUNTIME_DIR?.trim() ||
  path.join(webRoot, ".playwright-runtime", "20260426-05", "local");

export const voucherFiles = {
  failXlsx: path.join(webRoot, "tests/e2e/fixtures/voucher-files/fail-voucher.xlsx"),
  passPdf: path.join(webRoot, "tests/e2e/fixtures/voucher-files/pass-invoice.pdf"),
  warnJpg: path.join(webRoot, "tests/e2e/fixtures/voucher-files/warn-receipt.jpg"),
} as const;

export const statusFixtureJobIds = {
  fail: "e2e-invoice-ocr-fail",
  pass: "e2e-invoice-ocr-pass",
  warn: "e2e-invoice-ocr-warn",
} as const;

export async function registerVitestPlaceholderForPlaywrightSuite(suiteName: string) {
  if (process.env.VITEST !== "true") {
    return false;
  }

  // 中文注释：Vitest 默认会扫描 `*.spec.ts`，但这些文件的真实 runner 是 Playwright。
  // 这里只在 Vitest 环境注册 skipped 占位 suite，避免单元测试把 e2e 文件当成空文件失败。
  const { describe, it } = await import("vitest");
  describe.skip(`${suiteName} (Playwright e2e)`, () => {
    it("runs through pnpm --filter web test:e2e", () => undefined);
  });
  return true;
}

export async function newRolePage(browser: Browser, role: E2ERole, testInfo: TestInfo) {
  const context = await browser.newContext({
    baseURL: webBaseURL,
    recordHar: {
      content: "embed",
      mode: "full",
      path: testInfo.outputPath(`${role}.har`),
    },
  });
  await context.addInitScript(
    ({ sessionId }) => {
      // 中文注释：Web 路由守卫只认 localStorage 里的 session id。
      // e2e 不走登录表单，直接复用后端 seed 的 dev session，仍然通过
      // `/auth/context` 恢复真实角色和权限。
      window.localStorage.setItem("keeya_session_id", sessionId);
      window.localStorage.setItem("keeya_locale", "en-US");
    },
    { sessionId: e2eUsers[role].sessionId },
  );
  const page = await context.newPage();
  return { context, page };
}

export async function newApiContext(role: E2ERole): Promise<APIRequestContext> {
  return playwrightRequest.newContext({
    baseURL: apiBaseURL,
    extraHTTPHeaders: {
      "X-Keeya-Session-Id": e2eUsers[role].sessionId,
    },
  });
}

export async function expectApiOk(response: APIResponse) {
  expect(response.ok(), `${response.status()} ${response.url()}`).toBe(true);
}

export async function openAppPage(page: Page, pathName: string) {
  await page.goto(pathName);
  await expect(page.locator("body")).not.toContainText("Login required");
}

export async function captureStep(page: Page, testInfo: TestInfo, name: string) {
  const fileName = `${slug(name)}.png`;
  const screenshotPath = testInfo.outputPath(fileName);
  await page.screenshot({ fullPage: true, path: screenshotPath });
  await testInfo.attach(name, { contentType: "image/png", path: screenshotPath });
  return screenshotPath;
}

export async function attachVoucherInMainChat(page: Page, filePath: string) {
  const uploadResponse = page.waitForResponse(
    (response) =>
      response.url().includes("/api/source-files") &&
      response.request().method() === "POST",
    { timeout: 30_000 },
  );
  const chooserPromise = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: /Attach file|Joindre un fichier|Attach or take/i }).first().click();
  const chooser = await chooserPromise;
  await chooser.setFiles(filePath);
  await expectBrowserResponseOk(await uploadResponse);
  await expect(page.getByText(path.basename(filePath), { exact: false })).toBeVisible({
    timeout: 15_000,
  });
}

export async function sendMainChatMessage(page: Page, message: string) {
  await page.getByLabel("Keeya message").fill(message);
  await page.getByRole("button", { name: /Send message|Envoyer le message|Queue message/i }).click();
}

export async function submitApprovalCardFromMainChat(page: Page) {
  const card = page.locator(".keeya-main-chat-approval-submit-card").last();
  return submitApprovalCard(card);
}

export async function submitApprovalCard(card: Locator) {
  // AI 编辑注释：E2E runtime 可能以英文、中文或法文 locale 启动；
  // 这里锁定的是提交按钮动作，而不是某一种语言的文案。
  const submitButton = card.getByRole("button", {
    name: /提交审批|Submit approval|Soumettre l'approbation/i,
  });
  await expect(submitButton).toBeEnabled({ timeout: 45_000 });
  const page = card.page();
  const submitResponsePromise = page.waitForResponse(
    (response) =>
      response.url().includes("/api/approvals/drafts/") &&
      response.url().endsWith("/submit") &&
      response.request().method() === "POST",
    { timeout: 30_000 },
  );
  await submitButton.click();
  const confirmButton = card.getByRole("button", {
    name: /确认提交|Confirm submission|Confirmer l'envoi/i,
  });
  if (await confirmButton.isVisible({ timeout: 5_000 }).catch(() => false)) {
    await confirmButton.click();
  }
  const submitResponse = await submitResponsePromise;
  await expectBrowserResponseOk(submitResponse);
  return (await submitResponse.json()) as {
    ticket: {
      current_node?: string | null;
      id: string;
      status: string;
      ticket_version?: number;
    };
  };
}

export async function approveTicketToApproved(ticketId: string) {
  const departmentApi = await newApiContext("departmentHead");
  const financeApi = await newApiContext("finance");
  try {
    const initialResponse = await departmentApi.get(`/api/approvals/${ticketId}`);
    await expectApiOk(initialResponse);
    let detail = (await initialResponse.json()) as {
      ticket: { current_node?: string | null; status: string; ticket_version?: number };
    };
    let ticketVersion = detail.ticket.ticket_version ?? 1;
    if (detail.ticket.current_node === "department_review" || detail.ticket.status === "pending_department_head") {
      const departmentApproval = await departmentApi.post(`/api/approvals/${ticketId}/approve`, {
        data: {
          comment: "Playwright department approval",
          ticket_version: ticketVersion,
        },
      });
      await expectApiOk(departmentApproval);
      detail = (await departmentApproval.json()) as typeof detail;
      ticketVersion = detail.ticket.ticket_version ?? ticketVersion;
    }

    const financeApproval = await financeApi.post(`/api/approvals/${ticketId}/approve`, {
      data: {
        comment: "Playwright finance approval",
        ticket_version: ticketVersion,
      },
    });
    await expectApiOk(financeApproval);
    return (await financeApproval.json()) as {
      ticket: { current_node?: string | null; status: string; ticket_version?: number };
    };
  } finally {
    await departmentApi.dispose();
    await financeApi.dispose();
  }
}

export function readReviewTicketId() {
  return fs.readFileSync(path.join(runtimeDir, "review-ticket-id.txt"), "utf-8").trim();
}

export function repoPath(...segments: string[]) {
  return path.join(repoRoot, ...segments);
}

async function expectBrowserResponseOk(response: Response) {
  expect(response.ok(), `${response.request().method()} ${response.url()}`).toBe(true);
}

function slug(value: string) {
  return value
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");
}
