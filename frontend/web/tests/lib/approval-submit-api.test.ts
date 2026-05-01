import { describe, expect, it, vi } from "vitest";

import type { MainChatApprovalSubmitEntry } from "@/lib/main-chat-approval-submit-card";
import { requestJson } from "@/lib/api-client";
import { submitMainChatApprovalSubmitCard } from "@/lib/approval-submit-api";

vi.mock("@/lib/api-client", () => ({
  requestJson: vi.fn(),
}));

const requestJsonMock = vi.mocked(requestJson);

describe("approval submit API", () => {
  it("posts the canonical draft submit path returned by the card view model", async () => {
    const entry = {
      submitAction: {
        method: "POST",
        path: "/api/approvals/drafts/approval_draft_submit_1/submit",
        payload: {
          amount_minor: 18500,
          purpose_description: "我要报销",
          ticket_version: 1,
        },
      },
    } as unknown as MainChatApprovalSubmitEntry;
    const response = {
      result_status: "ok",
      ticket: { id: "approval_draft_submit_1", status: "pending_finance" },
    };
    requestJsonMock.mockResolvedValueOnce(response);

    await expect(submitMainChatApprovalSubmitCard(entry)).resolves.toBe(response);

    // 中文注释：主聊天提交按钮不能再打到旧的 `/approvals/**` 路径。
    // 浏览器经 `/finance-api` 网关转发后，只有保留 `/api/approvals/**`
    // 才会命中 FastAPI 审批 router 并真正推进审批状态机。
    expect(requestJsonMock).toHaveBeenCalledWith(
      "/api/approvals/drafts/approval_draft_submit_1/submit",
      {
        body: {
          amount_minor: 18500,
          purpose_description: "我要报销",
          ticket_version: 1,
        },
        method: "POST",
      },
    );
  });

  it("does not expose a main chat draft save helper", async () => {
    const approvalSubmitApi = await import("@/lib/approval-submit-api");

    // 中文注释：Main Chat 卡片现在只在“提交审批”时携带当前编辑字段。
    // 模块层不再暴露保存草稿 helper，避免 UI 或历史卡片重新触发 draft save API。
    expect(approvalSubmitApi).not.toHaveProperty("saveMainChatApprovalDraftCard");
  });
});
