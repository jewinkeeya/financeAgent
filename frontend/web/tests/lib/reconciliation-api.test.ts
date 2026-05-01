import { beforeEach, describe, expect, it, vi } from "vitest";

import { requestJson } from "@/lib/api-client";
import {
  buildReconciliationWorkbenchPath,
  fetchReconciliationWorkbench,
} from "../../src/lib/reconciliation-api";

vi.mock("@/lib/api-client", () => ({
  requestJson: vi.fn(),
}));

const requestJsonMock = vi.mocked(requestJson);

describe("reconciliation api adapter", () => {
  beforeEach(() => {
    requestJsonMock.mockReset();
  });

  it("reads the approval-transaction match workbench from its own endpoint", async () => {
    const response = {
      company_id: "company_demo",
      items: [],
      page: 2,
      page_size: 25,
      summary: {
        matched: 20,
        missing_approval: 0,
        needs_action: 1,
        partial: 1,
        total: 21,
      },
      total: 0,
    };
    requestJsonMock.mockResolvedValueOnce(response);

    expect(buildReconciliationWorkbenchPath({ page: 2, pageSize: 25, status: "Partial_Match" })).toBe(
      "/api/reconciliation/workbench?page=2&page_size=25&status=Partial_Match",
    );
    await expect(fetchReconciliationWorkbench({ page: 2, pageSize: 25, status: "Partial_Match" })).resolves.toBe(
      response,
    );

    // AI 编辑注释：Reconciliation 页面必须消费独立 workbench read model。
    // 这里显式禁止请求 transactions 列表，防止左侧入口再次退回流水筛选页。
    expect(requestJsonMock).toHaveBeenCalledWith(
      "/api/reconciliation/workbench?page=2&page_size=25&status=Partial_Match",
    );
    expect(JSON.stringify(requestJsonMock.mock.calls)).not.toContain("/api/transactions");
  });
});
