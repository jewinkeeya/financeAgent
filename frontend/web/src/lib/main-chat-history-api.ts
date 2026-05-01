import { requestJson } from "@/lib/api-client";
import {
  COPILOT_CLIENT_PLATFORM_HEADER,
  type MainChatClientPlatform,
} from "@/lib/copilot-client-platform";

const CHAT_REQUEST_SOURCE = "chat";

export type MainChatArchivedMessage = {
  content?: unknown;
  id?: string;
  metadata?: Record<string, unknown>;
  role?: string;
};

export type MainChatHistoryResponse = {
  agent_id: string;
  client_platform: MainChatClientPlatform;
  entry_point: string;
  has_more: boolean;
  messages: MainChatArchivedMessage[];
  next_before_sequence_no: number | null;
  thread_id: string;
};

export async function fetchRecentMainChatHistory(
  agentId: string,
  clientPlatform: MainChatClientPlatform,
  options: {
    beforeSequenceNo?: number | null;
    limit?: number;
  } = {},
) {
  const query = new URLSearchParams();
  if (typeof options.limit === "number") {
    query.set("limit", String(options.limit));
  }
  if (typeof options.beforeSequenceNo === "number") {
    query.set("before_sequence_no", String(options.beforeSequenceNo));
  }
  const path = query.size > 0
    ? `/copilotkit/agent/${agentId}/history/recent?${query.toString()}`
    : `/copilotkit/agent/${agentId}/history/recent`;

  // 中文注释：最近历史查询和 CopilotKit runtime 一样走正式 session + chat request-source，
  // 这样后端可以复用同一套鉴权恢复链路，并按 web/desktop 平台隔离聊天归档。
  return requestJson<MainChatHistoryResponse>(
    path,
    {
      headers: {
        [COPILOT_CLIENT_PLATFORM_HEADER]: clientPlatform,
        "X-Keeya-Request-Source": CHAT_REQUEST_SOURCE,
      },
    },
  );
}
