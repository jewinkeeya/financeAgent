import {
  buildMainChatApprovalSubmitEntry,
  type MainChatApprovalSubmitEntry,
  withMainChatApprovalOriginalCardAnchors,
} from "@/lib/main-chat-approval-submit-card";
import {
  buildMainChatTaskActionEntry,
  type MainChatTaskActionEntry,
} from "@/lib/main-chat-run-result";
import {
  buildMainChatReportResultEntry,
  type MainChatReportResultEntry,
} from "@/lib/main-chat-report-result-card";

export type MainChatRunResultMessageLike = {
  content?: unknown;
  id?: unknown;
  metadata?: unknown;
  role?: unknown;
};

export function collectApprovalSubmitEntriesFromAssistantMessages(
  messages: ReadonlyArray<MainChatRunResultMessageLike>,
) {
  const entries: MainChatApprovalSubmitEntry[] = [];
  const seenAnchorMessageIds = new Set<string>();

  for (const message of messages) {
    const entry = buildApprovalSubmitEntryFromAssistantMessage(message);
    if (!entry || seenAnchorMessageIds.has(entry.anchorMessageId)) {
      continue;
    }

    // AI 编辑注释：审批卡属于产生它的 assistant message，而不是 Main Chat 的全局最新状态。
    // 这里按 anchorMessageId 保留每条历史回复自己的卡片，避免用户继续追问时旧审批单从对话流消失。
    seenAnchorMessageIds.add(entry.anchorMessageId);
    entries.push(entry);
  }

  return withMainChatApprovalOriginalCardAnchors(entries);
}

export function collectReportResultEntriesFromAssistantMessages(
  messages: ReadonlyArray<MainChatRunResultMessageLike>,
) {
  const entries: MainChatReportResultEntry[] = [];
  const seenAnchorMessageIds = new Set<string>();

  for (const message of messages) {
    const entry = buildReportResultEntryFromAssistantMessage(message, messages);
    if (!entry || seenAnchorMessageIds.has(entry.anchorMessageId)) {
      continue;
    }

    // AI 编辑注释：报表结果卡片和审批卡一样属于产生它的 assistant message。
    // 这里按消息锚点恢复历史卡片，避免用户刷新 Main Chat 后只剩 Markdown 链接。
    seenAnchorMessageIds.add(entry.anchorMessageId);
    entries.push(entry);
  }

  return entries;
}

export function buildTaskActionEntryFromLatestAssistantMessage(
  messages: ReadonlyArray<MainChatRunResultMessageLike>,
) {
  return buildTaskActionEntryFromAssistantMessage(findLatestAssistantMessage(messages));
}

export function buildApprovalSubmitEntryFromAssistantMessage(
  message: MainChatRunResultMessageLike | null,
) {
  if (!message || typeof message.id !== "string") {
    return null;
  }

  const metadata = readObject(message.metadata);
  const runResult = metadata?.keeya_run_result;
  if (!runResult) {
    return null;
  }

  return buildMainChatApprovalSubmitEntry(runResult, {
    anchorMessageId: message.id,
  });
}

export function buildReportResultEntryFromAssistantMessage(
  message: MainChatRunResultMessageLike | null,
  messages: ReadonlyArray<MainChatRunResultMessageLike> = [],
) {
  if (!message || typeof message.id !== "string") {
    return null;
  }

  const metadata = readObject(message.metadata);
  const runResult = metadata?.keeya_run_result;
  if (!runResult) {
    return null;
  }

  // AI 编辑注释：报表卡片的展示语言不是全局 workspace locale，而是这一次
  // Main Chat 提问的语言。这里只读取当前 assistant 消息前最近一条 user content，
  // 不从 assistant 自然语言正文反推业务状态，避免聊天文本变成报表事实源。
  return buildMainChatReportResultEntry(runResult, {
    anchorMessageId: message.id,
    userMessageText: findNearestUserMessageTextBeforeMessage(messages, message.id),
  });
}

export function findLatestAssistantMessageId(
  messages: ReadonlyArray<MainChatRunResultMessageLike>,
) {
  const latestAssistantMessage = findLatestAssistantMessage(messages);
  if (!latestAssistantMessage || typeof latestAssistantMessage.id !== "string") {
    return null;
  }
  return latestAssistantMessage.id;
}

export function findLatestUserMessageTextBeforeLatestAssistantMessage(
  messages: ReadonlyArray<MainChatRunResultMessageLike>,
) {
  const latestAssistantMessage = findLatestAssistantMessage(messages);
  if (!latestAssistantMessage || typeof latestAssistantMessage.id !== "string") {
    return null;
  }
  return findNearestUserMessageTextBeforeMessage(messages, latestAssistantMessage.id);
}

function buildTaskActionEntryFromAssistantMessage(
  message: MainChatRunResultMessageLike | null,
): MainChatTaskActionEntry | null {
  if (!message || typeof message.id !== "string") {
    return null;
  }

  const metadata = readObject(message.metadata);
  const runResult = metadata?.keeya_run_result;
  if (!runResult) {
    return null;
  }

  return buildMainChatTaskActionEntry(runResult, {
    anchorMessageId: message.id,
  });
}

function findLatestAssistantMessage(
  messages: ReadonlyArray<MainChatRunResultMessageLike>,
) {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message?.role === "assistant" && typeof message.id === "string") {
      return message;
    }
  }
  return null;
}

function findNearestUserMessageTextBeforeMessage(
  messages: ReadonlyArray<MainChatRunResultMessageLike>,
  anchorMessageId: string,
) {
  const anchorIndex = messages.findIndex((message) => message.id === anchorMessageId);
  if (anchorIndex < 0) {
    return null;
  }

  for (let index = anchorIndex - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message?.role !== "user") {
      continue;
    }
    const text = readMessageText(message.content);
    if (text) {
      return text;
    }
  }

  return null;
}

function readMessageText(content: unknown): string | null {
  if (typeof content === "string") {
    return normalizeText(content);
  }

  if (Array.isArray(content)) {
    const parts = content.flatMap((item) => {
      const object = readObject(item);
      const text =
        readText(object?.text) ??
        readText(object?.content) ??
        readText(object?.value);
      return text ? [text] : [];
    });
    return normalizeText(parts.join("\n"));
  }

  const object = readObject(content);
  return normalizeText(
    readText(object?.text) ??
    readText(object?.content) ??
    readText(object?.value) ??
    "",
  );
}

function normalizeText(value: string) {
  const normalized = value.trim();
  return normalized ? normalized : null;
}

function readText(value: unknown) {
  return typeof value === "string" ? value : null;
}

function readObject(value: unknown) {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return null;
  }
  return value as Record<string, unknown>;
}
