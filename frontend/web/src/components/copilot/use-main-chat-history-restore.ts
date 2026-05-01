import { useAgent } from "@copilotkit/react-core/v2";
import { useCallback, useEffect, useRef, useState } from "react";

import {
  cloneMainChatArchivedMessages,
  countRenderableMainChatMessages,
  decideMainChatHistoryRestore,
  restoreArchivedMainChatMessagesToLatestEmptyAgent,
} from "@/components/copilot/main-chat-history-restore-policy";
import {
  mergeArchivedHistoryPages,
  prependArchivedMessagesToLiveThread,
} from "@/components/copilot/main-chat-history-pagination";
import { fetchRecentMainChatHistory } from "@/lib/main-chat-history-api";
import type {
  MainChatArchivedMessage,
  MainChatHistoryResponse,
} from "@/lib/main-chat-history-api";
import type { MainChatClientPlatform } from "@/lib/copilot-client-platform";

const MAIN_CHAT_HISTORY_PAGE_SIZE = 20;
const MAIN_CHAT_PREPEND_RESTORE_MAX_WAIT_MS = 400;
/**
 * 中文注释：CopilotKit 底层 `use-stick-to-bottom` 在内容正向增长后，
 * 会保留大约 350ms 的“继续贴底”动画窗口。
 * Main Chat 顶部 prepend 历史时，必须让我们自己的阅读锚点保护时长覆盖这段窗口，
 * 否则第三方库会在稍晚一点的 resize / retain tick 中把视口重新拉回底部。
 */
const MAIN_CHAT_STICK_TO_BOTTOM_RETAIN_ANIMATION_MS = 350;
const MAIN_CHAT_PREPEND_STABILIZE_MIN_DURATION_MS =
  MAIN_CHAT_STICK_TO_BOTTOM_RETAIN_ANIMATION_MS + 200;
/**
 * 中文注释：`expiresAt` 是在发起 prepend 时就写入的，而 DOM 高度真正长出来可能要再等
 * 一个异步提交窗口。因此这里要同时覆盖：
 * 1. 等待 prepend DOM 真正插入的最长观察时间；
 * 2. 插入后抵消底层 retain 动画的最小时长；
 * 3. 少量额外冗余，避免慢机器上在窗口边缘再次被吸到底部。
 */
const MAIN_CHAT_PREPEND_TARGET_SCROLL_RETENTION_MS =
  MAIN_CHAT_PREPEND_RESTORE_MAX_WAIT_MS +
  MAIN_CHAT_PREPEND_STABILIZE_MIN_DURATION_MS +
  150;

type UseMainChatHistoryRestoreInput = {
  agentId: string;
  clientPlatform: MainChatClientPlatform;
  prependAnchorRef: { current: MainChatHistoryPrependAnchor | null };
  threadId: string;
};

type LoadHistoryPageMode = "prepend" | "replace";
export type MainChatHistoryRestoreStatus = "idle" | "loading" | "resolved" | "error";

export type MainChatHistoryPrependAnchor = {
  expiresAt: number;
  protectionSessionId: number;
  scrollHeightBeforePrepend: number;
  scrollTopBeforePrepend: number;
};

export function useMainChatHistoryRestore({
  agentId,
  clientPlatform,
  prependAnchorRef,
  threadId,
}: UseMainChatHistoryRestoreInput) {
  const { agent } = useAgent({
    agentId,
    threadId,
    updates: [],
  });
  const latestAgentRef = useRef(agent);
  /**
   * 中文注释：历史回放请求可能跨多个 render 才返回，而 CopilotKit 会在 runtime 接通后
   * 把 `useAgent()` 暴露的实例从 provisional agent 切到正式的 thread clone。
   * 这里把最新 agent 保存在 ref 中，确保异步返回的历史总是写回当前界面真正绑定的实例。
   */
  latestAgentRef.current = agent;
  const cachedArchivedMessagesRef = useRef<MainChatArchivedMessage[]>([]);
  const hasRequestedRemoteHistoryRef = useRef(false);
  const isRemoteFetchInFlightRef = useRef(false);
  const isHistoryRestoreMountedRef = useRef(false);
  const historyRestoreRequestSequenceRef = useRef(0);
  const hasOlderHistoryRef = useRef(false);
  const activeHistoryScrollProtectionIdRef = useRef(0);
  const nextBeforeSequenceNoRef = useRef<number | null>(null);
  const [hasOlderHistory, setHasOlderHistory] = useState(false);
  const [historyRestoreStatus, setHistoryRestoreStatus] =
    useState<MainChatHistoryRestoreStatus>("idle");
  const [isLoadingOlderHistory, setIsLoadingOlderHistory] = useState(false);

  const applyHistoryPageMetadata = useCallback((history: MainChatHistoryResponse) => {
    hasOlderHistoryRef.current = history.has_more;
    nextBeforeSequenceNoRef.current = history.next_before_sequence_no;
    setHasOlderHistory(history.has_more);
  }, []);
  const cancelHistoryPrependProtection = useCallback(() => {
    /**
     * 中文注释：每次取消都通过递增 session id 让旧的 rAF 观察器自然失效，
     * 不需要在多个闭包里保存可变取消句柄。
     * 这样用户连续上拉、切回底部、再重新上拉时，上一轮 prepend 的滚动保护
     * 不会继续把新的手势拖回旧位置。
     */
    activeHistoryScrollProtectionIdRef.current += 1;
    prependAnchorRef.current = null;
  }, [prependAnchorRef]);

  const loadHistoryPage = useCallback(
    async ({
      beforeSequenceNo,
      mode,
      scrollElement = null,
    }: {
      beforeSequenceNo?: number | null;
      mode: LoadHistoryPageMode;
      scrollElement?: HTMLElement | null;
    }) => {
      if (isRemoteFetchInFlightRef.current) {
        return;
      }

      const requestedByAgent = agent;
      isRemoteFetchInFlightRef.current = true;
      if (mode === "prepend") {
        setIsLoadingOlderHistory(true);
      }

      const scrollHeightBeforePrepend = scrollElement?.scrollHeight ?? null;
      const scrollTopBeforePrepend = scrollElement?.scrollTop ?? null;

      try {
        const history = await fetchRecentMainChatHistory(agentId, clientPlatform, {
          beforeSequenceNo,
          limit: MAIN_CHAT_HISTORY_PAGE_SIZE,
        });
        const resolvedMessages = resolveRestorableHistoryMessages(history, threadId);

        applyHistoryPageMetadata(history);

        if (resolvedMessages.length == 0) {
          return;
        }

        if (mode === "replace") {
          cachedArchivedMessagesRef.current = resolvedMessages;

          restoreArchivedMainChatMessagesToLatestEmptyAgent({
            archivedMessages: resolvedMessages,
            latestAgent: latestAgentRef.current,
            requestedByAgent,
          });
          return;
        }

        cachedArchivedMessagesRef.current = mergeArchivedHistoryPages(
          resolvedMessages,
          cachedArchivedMessagesRef.current,
        );

        const targetAgent = latestAgentRef.current ?? requestedByAgent;
        targetAgent.setMessages(
          prependArchivedMessagesToLiveThread(
            resolvedMessages,
            targetAgent.messages ?? [],
          ) as Parameters<typeof targetAgent.setMessages>[0],
        );

        if (
          scrollElement &&
          scrollHeightBeforePrepend !== null &&
          scrollTopBeforePrepend !== null
        ) {
          const protectionSessionId = activeHistoryScrollProtectionIdRef.current + 1;
          activeHistoryScrollProtectionIdRef.current = protectionSessionId;
          prependAnchorRef.current = {
            expiresAt:
              performance.now() + MAIN_CHAT_PREPEND_TARGET_SCROLL_RETENTION_MS,
            protectionSessionId,
            scrollHeightBeforePrepend,
            scrollTopBeforePrepend,
          };
          restoreMainChatPrependAnchor({
            activeHistoryScrollProtectionIdRef,
            protectionSessionId,
            scrollElement,
            scrollHeightBeforePrepend,
            scrollTopBeforePrepend,
          });
        }
      } finally {
        isRemoteFetchInFlightRef.current = false;
        if (mode === "prepend") {
          setIsLoadingOlderHistory(false);
        }
      }
    },
    [
      agent,
      agentId,
      applyHistoryPageMetadata,
      clientPlatform,
      prependAnchorRef,
      threadId,
    ],
  );

  const loadOlderHistory = useCallback(
    (scrollElement: HTMLElement | null) => {
      if (!hasOlderHistoryRef.current || nextBeforeSequenceNoRef.current == null) {
        return;
      }

      void loadHistoryPage({
        beforeSequenceNo: nextBeforeSequenceNoRef.current,
        mode: "prepend",
        scrollElement,
      }).catch(() => {
        // 中文注释：上拉补历史失败时不抛到全局，避免把一次临时网络抖动升级成整个 Main Chat 崩溃。
        // 这里保留现有 cursor 和 hasMore 状态，让用户再次上拉时仍然可以继续重试。
      });
    },
    [loadHistoryPage],
  );

  useEffect(() => {
    let isCancelled = false;
    isHistoryRestoreMountedRef.current = true;

    const restoreFromArchiveIfNeeded = () => {
      const decision = decideMainChatHistoryRestore({
        cachedArchivedMessageCount: cachedArchivedMessagesRef.current.length,
        hasRequestedRemoteHistory: hasRequestedRemoteHistoryRef.current,
        isRemoteFetchInFlight: isRemoteFetchInFlightRef.current,
        liveMessageCount: countRenderableMainChatMessages(agent.messages),
      });

      if (decision.type === "apply_cached") {
        setHistoryRestoreStatus("resolved");
        // 中文注释：CopilotKit 会在 Main Chat 组件重新挂载或 reconnect 时先执行 `connectAgent`，
        // 而 `connectAgent` 内部会主动把 thread messages 清空。
        // 这里通过 agent 内部订阅直接监听“消息已被清空”的瞬间，
        // 只在需要时把缓存历史重新灌回去，避免为了监听消息流而把整个 Main Chat 顶层组件
        // 跟着每个 streaming chunk 一起重渲染，造成聊天窗口抖动。
        agent.setMessages(
          cloneMainChatArchivedMessages(cachedArchivedMessagesRef.current) as Parameters<
            typeof agent.setMessages
          >[0],
        );
        return;
      }

      if (decision.type !== "fetch_remote") {
        setHistoryRestoreStatus((currentStatus) =>
          currentStatus === "idle" ? "resolved" : currentStatus,
        );
        return;
      }

      hasRequestedRemoteHistoryRef.current = true;
      const historyRestoreRequestSequence =
        historyRestoreRequestSequenceRef.current + 1;
      historyRestoreRequestSequenceRef.current = historyRestoreRequestSequence;
      setHistoryRestoreStatus("loading");

      void loadHistoryPage({
        mode: "replace",
      })
        .then(() => {
          if (
            isHistoryRestoreMountedRef.current &&
            historyRestoreRequestSequenceRef.current === historyRestoreRequestSequence
          ) {
            setHistoryRestoreStatus("resolved");
          }
        })
        .catch(() => {
          if (
            !isHistoryRestoreMountedRef.current ||
            historyRestoreRequestSequenceRef.current !== historyRestoreRequestSequence
          ) {
            return;
          }

          hasRequestedRemoteHistoryRef.current = false;
          setHistoryRestoreStatus("error");

          // 中文注释：历史恢复失败不应阻断当前聊天继续使用；
          // 但这里会把 `hasRequestedRemoteHistory` 复位，确保后续如果 thread 再次为空时，
          // 仍有机会重试，而不是把本次临时网络失败永久缓存成“没有历史”。
        });
    };

    restoreFromArchiveIfNeeded();

    const subscription = agent.subscribe({
      onMessagesChanged: () => {
        if (isCancelled) {
          return;
        }
        restoreFromArchiveIfNeeded();
      },
    });

    return () => {
      isCancelled = true;
      /**
       * 中文注释：React StrictMode 会先执行一次 effect cleanup 再立即重跑 effect。
       * 不能只依赖本次闭包里的 `isCancelled` 判断远程历史请求是否仍有效；
       * 否则首次请求返回时会被旧 cleanup 误挡，`historyRestoreStatus` 永久停在 loading。
       * 这里用 mounted ref + 请求序号判断“当前组件仍然接收这一轮恢复结果”。
       */
      isHistoryRestoreMountedRef.current = false;
      subscription.unsubscribe();
    };
  }, [agent, loadHistoryPage]);

  return {
    cancelHistoryPrependProtection,
    hasOlderHistory,
    historyRestoreStatus,
    isLoadingOlderHistory,
    loadOlderHistory,
  };
}

function resolveRestorableHistoryMessages(
  history: MainChatHistoryResponse,
  threadId: string,
) {
  // 中文注释：只允许把当前固定 Main Chat thread 的归档消息恢复回来。
  // 如果后端返回了别的入口端/别的 thread 最近历史，这里直接丢弃，避免串会话。
  if (history.thread_id !== threadId) {
    return [];
  }

  if (history.messages.length === 0) {
    return [];
  }

  return history.messages;
}

function restoreMainChatPrependAnchor({
  activeHistoryScrollProtectionIdRef,
  protectionSessionId,
  scrollElement,
  scrollHeightBeforePrepend,
  scrollTopBeforePrepend,
}: {
  activeHistoryScrollProtectionIdRef: { current: number };
  protectionSessionId: number;
  scrollElement: HTMLElement;
  scrollHeightBeforePrepend: number;
  scrollTopBeforePrepend: number;
}) {
  const restoreDeadlineAt = performance.now() + MAIN_CHAT_PREPEND_RESTORE_MAX_WAIT_MS;

  /**
   * 中文注释：Main Chat 的 prepend 是“先 setMessages，再由 React / CopilotKit 在后续提交 DOM”。
   * 真实高度增长未必会出现在下一帧；如果只等固定 3~4 帧，慢一点的提交就会错过恢复窗口，
   * 用户最终会停在列表顶部。这里改为在一个短时间窗内持续观察 scrollHeight，
   * 一旦发现历史页已经插入到视图树，就立刻按高度差把视口锚点补回去。
   */
  const waitForPrependHeight = () => {
    if (
      !scrollElement.isConnected ||
      activeHistoryScrollProtectionIdRef.current !== protectionSessionId
    ) {
      return;
    }

    const scrollHeightDelta = scrollElement.scrollHeight - scrollHeightBeforePrepend;
    if (scrollHeightDelta > 0) {
      const targetScrollTop = scrollTopBeforePrepend + scrollHeightDelta;
      stabilizeMainChatScrollTop({
        activeHistoryScrollProtectionIdRef,
        protectionSessionId,
        remainingDurationMs: MAIN_CHAT_PREPEND_STABILIZE_MIN_DURATION_MS,
        scrollElement,
        targetScrollTop,
      });
      return;
    }

    if (performance.now() >= restoreDeadlineAt) {
      return;
    }

    window.requestAnimationFrame(waitForPrependHeight);
  };

  window.requestAnimationFrame(waitForPrependHeight);
}

function stabilizeMainChatScrollTop({
  activeHistoryScrollProtectionIdRef,
  protectionSessionId,
  remainingDurationMs,
  scrollElement,
  targetScrollTop,
}: {
  activeHistoryScrollProtectionIdRef: { current: number };
  protectionSessionId: number;
  remainingDurationMs: number;
  scrollElement: HTMLElement;
  targetScrollTop: number;
}) {
  if (
    !scrollElement.isConnected ||
    activeHistoryScrollProtectionIdRef.current !== protectionSessionId
  ) {
    return;
  }

  /**
   * 中文注释：把更早历史插入顶部后，我们希望用户当前看到的正文完全不动。
   * 这里不仅立即回写目标 scrollTop，还会在随后的若干帧里重复校准，
   * 用来抵消 CopilotKit 内部可能出现的自动贴底 / 自动对齐行为，确保最后稳定停在原阅读位置。
   */
  if (Math.abs(scrollElement.scrollTop - targetScrollTop) > 1) {
    scrollElement.scrollTop = targetScrollTop;
  }

  if (remainingDurationMs <= 0) {
    return;
  }

  const frameScheduledAt = performance.now();
  window.requestAnimationFrame(() => {
    /**
     * 中文注释：底层 `use-stick-to-bottom` 在正向 resize 后会继续跑一段 retain 动画，
     * 固定重复 6 帧在高刷新率或慢渲染机器上都可能比它更早结束，保护一撤就又被吸到底部。
     * 这里改成按“剩余保护时长”递减，只要还处在 prepend 保护窗口，就持续把滚动条校准回原阅读锚点。
     */
    stabilizeMainChatScrollTop({
      activeHistoryScrollProtectionIdRef,
      protectionSessionId,
      remainingDurationMs: Math.max(
        0,
        remainingDurationMs - (performance.now() - frameScheduledAt),
      ),
      scrollElement,
      targetScrollTop,
    });
  });
}
