import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import {
  buildInvoiceDetailPath,
  buildInvoicesListPath,
} from "../../src/lib/invoices-api";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("invoices api adapter", () => {
  it("builds api-prefixed list and detail paths from the real backend contract", () => {
    // AI 编辑注释：凭证模块这次要彻底切离 workspace-demo-data，
    // 因此这里先锁定真实 API 路径协议，避免后续页面表面改成异步加载，
    // 底层 helper 却又悄悄退回到本地静态数组或错误根路径。
    expect(buildInvoicesListPath()).toBe("/api/invoices");
    expect(buildInvoiceDetailPath("inv_123")).toBe("/api/invoices/inv_123");
    expect(buildInvoiceDetailPath("inv_123", { approvalTicketId: "approval_abc" })).toBe(
      "/api/invoices/inv_123?approval_ticket_id=approval_abc",
    );
  });

  it("keeps invoice reads inside dedicated api helpers instead of workspace demo data", () => {
    const source = readProjectFile("src/lib/invoices-api.ts");

    expect(source).toContain("requestJson");
    expect(source).not.toContain("workspace-demo-data");
  });
});
