export type MainChatHistoryRestoreDecision =
  | { type: "skip" }
  | { type: "fetch_remote" }
  | { type: "apply_cached" };

export type MainChatRenderableMessageLike = {
  role?: unknown;
};

export type MainChatHistoryWritableAgentLike<MessageLike> = {
  messages: ReadonlyArray<MainChatRenderableMessageLike> | null | undefined;
  setMessages(messages: MessageLike[]): void;
};

export type DecideMainChatHistoryRestoreInput = {
  cachedArchivedMessageCount: number;
  hasRequestedRemoteHistory: boolean;
  isRemoteFetchInFlight: boolean;
  liveMessageCount: number;
};

export function decideMainChatHistoryRestore({
  cachedArchivedMessageCount,
  hasRequestedRemoteHistory,
  isRemoteFetchInFlight,
  liveMessageCount,
}: DecideMainChatHistoryRestoreInput): MainChatHistoryRestoreDecision {
  // 中文注释：Main Chat 恢复策略遵循“优先保活当前 live thread，其次复用本次 mount 已拿到的归档，
  // 最后才回源查一次数据库”的顺序。
  // 这样既不会覆盖用户当前输入，也能覆盖 CopilotKit `connectAgent` 重连时清空 messages 的场景。
  if (liveMessageCount > 0) {
    return { type: "skip" };
  }

  if (cachedArchivedMessageCount > 0) {
    return { type: "apply_cached" };
  }

  if (isRemoteFetchInFlight || hasRequestedRemoteHistory) {
    return { type: "skip" };
  }

  return { type: "fetch_remote" };
}

export function countRenderableMainChatMessages(
  messages: ReadonlyArray<MainChatRenderableMessageLike> | null | undefined,
) {
  if (!messages || messages.length === 0) {
    return 0;
  }

  /**
   * 中文注释：Main Chat 的恢复守门只应该关注“用户此刻已经能看到的正文消息”，
   * 不能把 CopilotKit 运行时注入的 tool/system 等内部帧也算成 live thread。
   * 否则首屏虽然仍是空白，但恢复逻辑会误以为“线程已有内容”，直接跳过归档回放。
   */
  return messages.reduce((count, message) => {
    if (message?.role === "user" || message?.role === "assistant") {
      return count + 1;
    }
    return count;
  }, 0);
}

export function cloneMainChatArchivedMessages<MessageLike>(
  messages: MessageLike[],
) {
  /**
   * 中文注释：归档消息回放给 CopilotKit agent 后，运行时会继续在对象上写内部字段。
   * 这里保持深拷贝，避免缓存历史和当前 thread 共用同一份可变对象，
   * 导致下一次 thread 被清空后再恢复时拿到已经被污染过的历史快照。
   */
  if (typeof structuredClone === "function") {
    return structuredClone(messages);
  }

  return JSON.parse(JSON.stringify(messages)) as MessageLike[];
}

export function restoreArchivedMainChatMessagesToLatestEmptyAgent<MessageLike>({
  archivedMessages,
  latestAgent,
  requestedByAgent,
}: {
  archivedMessages: MessageLike[];
  latestAgent: MainChatHistoryWritableAgentLike<MessageLike> | null | undefined;
  requestedByAgent: MainChatHistoryWritableAgentLike<MessageLike>;
}) {
  /**
   * 中文注释：远程历史请求返回前，CopilotKit 可能已经把当前 thread 绑定到一个新的 agent clone。
   * 如果这里还把结果写回发请求时闭包里捕获的旧 agent，界面真正使用的新 agent 仍然是空的，
   * 用户就会看到“接口有数据，但聊天区空白”。
   * 因此恢复结果必须优先写到当前最新 agent；只有最新 agent 不存在时，才回退到旧实例。
   */
  const targetAgent = latestAgent ?? requestedByAgent;
  if (countRenderableMainChatMessages(targetAgent.messages) > 0) {
    return false;
  }

  targetAgent.setMessages(cloneMainChatArchivedMessages(archivedMessages));
  return true;
}
