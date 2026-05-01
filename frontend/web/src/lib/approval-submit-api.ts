import type { ApprovalWorkflowResponseContract } from "@keeya/contracts";

import { requestJson } from "@/lib/api-client";
import type { MainChatApprovalSubmitEntry } from "@/lib/main-chat-approval-submit-card";

export class ApprovalSubmitUnavailableError extends Error {
  constructor() {
    super("approval submit action is not available");
    this.name = "ApprovalSubmitUnavailableError";
  }
}

export async function submitMainChatApprovalSubmitCard(
  entry: MainChatApprovalSubmitEntry,
) {
  if (!entry.submitAction) {
    throw new ApprovalSubmitUnavailableError();
  }

  // AI 编辑注释：真实提交动作只能来自后端 P05-A payload 中的 submit_action。
  // 这里不按 ticket type 自行拼接 endpoint，避免在 20260422-02/03 契约未稳定时
  // 把前端猜测误连到正式审批创建接口，造成状态机或审计副作用。
  return requestJson<ApprovalWorkflowResponseContract>(entry.submitAction.path, {
    body: entry.submitAction.payload,
    method: entry.submitAction.method,
  });
}
