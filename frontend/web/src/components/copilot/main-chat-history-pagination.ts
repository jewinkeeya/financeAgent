import type { CopilotChatViewProps } from "@copilotkit/react-core/v2";

import type { MainChatArchivedMessage } from "@/lib/main-chat-history-api";

type MainChatLiveMessage = NonNullable<CopilotChatViewProps["messages"]>[number];

export const MAIN_CHAT_HISTORY_TOP_THRESHOLD_PX = 96;

/**
 * 中文注释：聊天历史回放和当前 live thread 共享一份 CopilotKit message 数组。
 * 当我们把旧分页 prepend 到顶部时，必须按消息 id 去重：
 * 1. 避免重复请求同一 cursor 时把同一条归档消息渲染两次；
 * 2. 避免 CopilotKit reconnect 后重新 apply cached page 时，把已有 live message 覆盖成重复项。
 */
export function mergeArchivedHistoryPages(
  olderMessages: MainChatArchivedMessage[],
  currentMessages: MainChatArchivedMessage[],
) {
  const seenMessageIds = new Set<string>();
  const mergedMessages: MainChatArchivedMessage[] = [];

  for (const message of [...olderMessages, ...currentMessages]) {
    const messageId = readArchivedMessageId(message);
    if (messageId && seenMessageIds.has(messageId)) {
      continue;
    }
    if (messageId) {
      seenMessageIds.add(messageId);
    }
    mergedMessages.push(message);
  }

  return mergedMessages;
}

/**
 * 中文注释：向当前 CopilotKit live thread 顶部插入旧消息分页时，同样需要保持幂等。
 * 这里保留已有 live thread 中较新的消息顺序，只在顶部补入此前不存在的更早历史。
 */
export function prependArchivedMessagesToLiveThread(
  olderMessages: MainChatArchivedMessage[],
  liveMessages: MainChatLiveMessage[],
) {
  const seenMessageIds = new Set<string>();
  const mergedMessages: MainChatLiveMessage[] = [];

  for (const message of [...olderMessages, ...liveMessages]) {
    const messageId = readArchivedMessageId(message);
    if (messageId && seenMessageIds.has(messageId)) {
      continue;
    }
    if (messageId) {
      seenMessageIds.add(messageId);
    }
    mergedMessages.push(message as MainChatLiveMessage);
  }

  return mergedMessages;
}

/**
 * 中文注释：CopilotKit 默认滚动容器位于 slot 内部，不直接暴露 ref 给业务层。
 * 这里通过顶部锚点向上回溯，找到真正持有 `overflow-y: auto|scroll` 的聊天容器，
 * 供“滚到顶部加载更多”与 prepend 后的滚动位置修正复用。
 */
export function resolveMainChatHistoryScrollElement(anchorElement: HTMLElement | null) {
  let currentElement = anchorElement?.parentElement ?? null;

  while (currentElement) {
    const computedStyle = window.getComputedStyle(currentElement);
    const overflowY = computedStyle.overflowY;
    if (
      (overflowY === "auto" || overflowY === "scroll") &&
      currentElement.scrollHeight > currentElement.clientHeight
    ) {
      return currentElement;
    }
    currentElement = currentElement.parentElement;
  }

  return null;
}

/**
 * 中文注释：只有当聊天滚动容器真的可滚动，且用户已经接近顶部时，才允许触发“加载更早消息”。
 * 这样可以避免在内容本来就不足一屏时，因为顶部锚点天然可见而自动把所有历史一次性拉完。
 */
export function shouldLoadOlderMainChatHistory(scrollElement: HTMLElement | null) {
  if (!scrollElement) {
    return false;
  }

  return (
    scrollElement.scrollHeight > scrollElement.clientHeight &&
    scrollElement.scrollTop <= MAIN_CHAT_HISTORY_TOP_THRESHOLD_PX
  );
}

function readArchivedMessageId(
  message: Pick<MainChatArchivedMessage, "id"> | Pick<MainChatLiveMessage, "id">,
) {
  return typeof message.id === "string" && message.id.trim() ? message.id : null;
}
