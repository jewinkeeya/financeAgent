import { beforeEach, describe, expect, it, vi } from "vitest";

import { requestJson } from "@/lib/api-client";
import {
  buildPostingFlowDetailPath,
  buildPostingFlowListPath,
  fetchPostingFlowDetail,
  fetchPostingFlowList,
} from "../../src/lib/posting-flow-api";

vi.mock("@/lib/api-client", () => ({
  requestJson: vi.fn(),
}));

const requestJsonMock = vi.mocked(requestJson);

describe("posting flow api adapter", () => {
  beforeEach(() => {
    requestJsonMock.mockReset();
  });

  it("reads the posting flow list from the dedicated read-only endpoint", async () => {
    const response = {
      company_id: "company_demo",
      items: [],
      page: 2,
      page_size: 25,
      summary: {
        draft: 0,
        not_started: 1,
        partially_posted: 2,
        pending_posting: 3,
        posted: 4,
        reversed: 0,
        total: 10,
      },
      total: 10,
    };
    requestJsonMock.mockResolvedValueOnce(response);

    expect(buildPostingFlowListPath({ page: 2, pageSize: 25, status: "partially_posted" })).toBe(
      "/api/posting/flow?page=2&page_size=25&status=partially_posted",
    );
    await expect(fetchPostingFlowList({ page: 2, pageSize: 25, status: "partially_posted" })).resolves.toBe(
      response,
    );

    // AI 编辑注释：Posting Flow 是 approval-ticket scoped 只读 read model。
    // 测试显式禁止它退回 reconciliation 或 transactions 查询态，避免前端自行拼接账务状态。
    expect(requestJsonMock).toHaveBeenCalledWith(
      "/api/posting/flow?page=2&page_size=25&status=partially_posted",
    );
    expect(JSON.stringify(requestJsonMock.mock.calls)).not.toContain("/api/transactions");
    expect(JSON.stringify(requestJsonMock.mock.calls)).not.toContain("/api/reconciliation/workbench");
  });

  it("deduplicates concurrent posting flow list reads for the same route", async () => {
    const response = {
      company_id: "company_demo",
      items: [],
      page: 1,
      page_size: 20,
      summary: {
        draft: 0,
        not_started: 0,
        partially_posted: 0,
        pending_posting: 0,
        posted: 0,
        reversed: 0,
        total: 0,
      },
      total: 0,
    };
    let resolveRequest: (value: typeof response) => void = () => {};
    requestJsonMock.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveRequest = resolve;
      }),
    );

    const firstRequest = fetchPostingFlowList({ page: 1, pageSize: 20 });
    const secondRequest = fetchPostingFlowList({ page: 1, pageSize: 20 });

    // AI 编辑注释：本地 React StrictMode 会重放页面 effect，两个完全相同的 GET
    // 只应该复用同一个 in-flight promise，避免 Posting Flow 点击一次打两次慢接口。
    expect(requestJsonMock).toHaveBeenCalledTimes(1);
    resolveRequest(response);
    await expect(firstRequest).resolves.toBe(response);
    await expect(secondRequest).resolves.toBe(response);
  });

  it("encodes the posting flow detail ticket id without using contracts or backend fallback routes", async () => {
    const response = { ticket_id: "approval/ticket 1" };
    requestJsonMock.mockResolvedValueOnce(response);

    expect(buildPostingFlowDetailPath("approval/ticket 1")).toBe(
      "/api/posting/flow/approval%2Fticket%201",
    );
    await expect(fetchPostingFlowDetail("approval/ticket 1")).resolves.toBe(response);

    // AI 编辑注释：详情页只能读取后端隐藏对象可见性的 detail endpoint。
    // 前端不得先查 approval、posting links 或 journal entries 来推断对象是否存在。
    expect(requestJsonMock).toHaveBeenCalledWith("/api/posting/flow/approval%2Fticket%201");
    expect(JSON.stringify(requestJsonMock.mock.calls)).not.toContain("/api/journal-entries");
  });
});
