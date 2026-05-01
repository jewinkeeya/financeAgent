import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/approval-api", () => ({
  fetchApprovalDetail: vi.fn(),
}));

import { ApiError } from "@/lib/api-client";
import { fetchApprovalDetail } from "@/lib/approval-api";
import {
  clearMainChatApprovalDetailCache,
  resolveMainChatApprovalDetail,
} from "@/lib/main-chat-approval-detail-cache";

describe("main chat approval detail cache", () => {
  beforeEach(() => {
    clearMainChatApprovalDetailCache();
    vi.mocked(fetchApprovalDetail).mockReset();
  });

  it("reuses in-flight detail requests for the same ticket", async () => {
    const detail = {
      action_logs: [],
      rule_hits: [],
      ticket: { id: "approval_1" },
      workflow_context: {},
    };
    vi.mocked(fetchApprovalDetail).mockResolvedValueOnce(detail as never);

    const [first, second] = await Promise.all([
      resolveMainChatApprovalDetail("approval_1"),
      resolveMainChatApprovalDetail("approval_1"),
    ]);

    expect(first).toBe(detail);
    expect(second).toBe(detail);
    expect(fetchApprovalDetail).toHaveBeenCalledTimes(1);
  });

  it("negative-caches 404 results for a short window", async () => {
    vi.mocked(fetchApprovalDetail).mockRejectedValueOnce(new ApiError("not found", 404));

    await expect(resolveMainChatApprovalDetail("approval_missing")).resolves.toBeNull();
    await expect(resolveMainChatApprovalDetail("approval_missing")).resolves.toBeNull();

    expect(fetchApprovalDetail).toHaveBeenCalledTimes(1);
  });
});
