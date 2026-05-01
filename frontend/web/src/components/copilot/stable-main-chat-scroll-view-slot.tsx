"use client";

import {
  CopilotChatView,
} from "@copilotkit/react-core/v2";
import {
  useEffect,
  useRef,
  useSyncExternalStore,
  type MutableRefObject,
  type ComponentProps,
  type ComponentType,
} from "react";

import type { CopilotUiCopy } from "@/components/copilot/keeya-copilot-composer";
import { resolveMainChatHistoryScrollElement } from "@/components/copilot/main-chat-history-pagination";
import type {
  MainChatHistoryPrependAnchor,
  MainChatHistoryRestoreStatus,
} from "@/components/copilot/use-main-chat-history-restore";

type StableMainChatScrollViewSlotState = {
  copy: CopilotUiCopy;
  hasOlderHistory: boolean;
  hasHistoryScrollIntent: boolean;
  historyPrependAnchorRef: {
    current: MainChatHistoryPrependAnchor | null;
  };
  historyRestoreStatus: MainChatHistoryRestoreStatus;
  isLoadingOlderHistory: boolean;
  onHistoryScrollIntent: () => void;
  onLoadOlderHistory: (scrollElement: HTMLElement | null) => void;
  scrollElementRef: {
    current: HTMLElement | null;
  };
  welcomeMessage: string;
};

type CopilotChatScrollViewProps = ComponentProps<typeof CopilotChatView.ScrollView>;
type InstantCopilotChatScrollViewProps = CopilotChatScrollViewProps & {
  initial?: "instant";
  resize?: "instant";
  targetScrollTop?: (
    defaultTargetScrollTop: number,
    context: { scrollElement: HTMLElement },
  ) => number;
};
type StableMainChatScrollViewStateListener = () => void;
type StableMainChatScrollViewStateSubscription = {
  getServerSnapshot: () => number;
  getSnapshot: () => number;
  notify: () => void;
  subscribe: (listener: StableMainChatScrollViewStateListener) => () => void;
};

function createMainChatScrollViewStateSubscription(): StableMainChatScrollViewStateSubscription {
  let stateVersion = 0;
  const listeners = new Set<StableMainChatScrollViewStateListener>();

  return {
    getServerSnapshot: () => stateVersion,
    getSnapshot: () => stateVersion,
    notify: () => {
      stateVersion += 1;
      listeners.forEach((listener) => listener());
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}

function notifyMainChatScrollViewStateSubscribers(
  subscriptionRef: MutableRefObject<StableMainChatScrollViewStateSubscription | null>,
) {
  subscriptionRef.current?.notify();
}

function resolveMainChatPrependTargetScrollTop(
  defaultTargetScrollTop: number,
  scrollElement: HTMLElement,
  prependAnchorRef: { current: MainChatHistoryPrependAnchor | null },
) {
  const prependAnchor = prependAnchorRef.current;
  if (!prependAnchor) {
    return defaultTargetScrollTop;
  }

  if (performance.now() > prependAnchor.expiresAt) {
    prependAnchorRef.current = null;
    return defaultTargetScrollTop;
  }

  const scrollHeightDelta =
    scrollElement.scrollHeight - prependAnchor.scrollHeightBeforePrepend;
  if (scrollHeightDelta <= 0) {
    return defaultTargetScrollTop;
  }

  /**
   * 中文注释：Main Chat 向顶部 prepend 历史时，这里告诉 CopilotKit 自己的
   * stick-to-bottom 运行时“本次目标位置不是底部，而是 prepend 前那一屏正文”。
   * 这样第三方库在处理 ResizeObserver 正增长时，会把滚动条稳定地保持在原阅读锚点，
   * 不再反复把视口吸回最新消息。
   */
  return Math.min(
    prependAnchor.scrollTopBeforePrepend + scrollHeightDelta,
    defaultTargetScrollTop,
  );
}

function StableMainChatHistoryTopAnchor({
  stateRef,
}: {
  stateRef: MutableRefObject<StableMainChatScrollViewSlotState>;
}) {
  const topAnchorRef = useRef<HTMLDivElement | null>(null);
  const pendingLoadFrameIdRef = useRef(0);
  const latestState = stateRef.current;

  useEffect(() => {
    stateRef.current.scrollElementRef.current = resolveMainChatHistoryScrollElement(
      topAnchorRef.current,
    );

    return () => {
      stateRef.current.scrollElementRef.current = null;
      if (pendingLoadFrameIdRef.current !== 0) {
        window.cancelAnimationFrame(pendingLoadFrameIdRef.current);
      }
    };
  }, []);

  return (
    <div
      ref={topAnchorRef}
      aria-live="polite"
      className="flex min-h-[28px] items-center justify-center px-3 pb-2 pt-1"
      data-testid="main-chat-history-top-anchor"
    >
      {latestState.isLoadingOlderHistory ? (
        <span className="text-[11px] font-semibold tracking-[0.08em] text-[#66758f]">
          {latestState.copy.composer.loadingEarlierMessagesLabel}
        </span>
      ) : latestState.hasOlderHistory ? (
        <button
          className="cursor-pointer text-[11px] font-semibold tracking-[0.08em] text-[#8a97ae] transition hover:text-[#51627f]"
          onClick={() => {
            latestState.onHistoryScrollIntent();
            const scrollElement = resolveMainChatHistoryScrollElement(topAnchorRef.current);
            if (!scrollElement) {
              return;
            }
            latestState.scrollElementRef.current = scrollElement;
            if (pendingLoadFrameIdRef.current !== 0) {
              window.cancelAnimationFrame(pendingLoadFrameIdRef.current);
              pendingLoadFrameIdRef.current = 0;
            }

            /**
             * 中文注释：手动点击“加载更早消息”也沿用下一帧调度，
             * 与顶部自动补页保持同一时序，避免第三方滚动库在同一帧里抢回底部位置。
             */
            pendingLoadFrameIdRef.current = window.requestAnimationFrame(() => {
              pendingLoadFrameIdRef.current = 0;
              stateRef.current.onLoadOlderHistory(
                scrollElement,
              );
            });
          }}
          type="button"
        >
          {latestState.copy.composer.loadEarlierMessagesLabel}
        </button>
      ) : null}
    </div>
  );
}

function StableMainChatWelcomeMessage({
  stateRef,
}: {
  stateRef: MutableRefObject<StableMainChatScrollViewSlotState>;
}) {
  const historyRestoreStatus = stateRef.current.historyRestoreStatus;
  const shouldRenderWelcomeMessage =
    (historyRestoreStatus === "resolved" || historyRestoreStatus === "error") &&
    !stateRef.current.hasOlderHistory &&
    stateRef.current.welcomeMessage.trim().length > 0;

  if (!shouldRenderWelcomeMessage) {
    return null;
  }

  return (
    <div className="keeya-main-chat-rail">
      {/* AI 编辑注释：欢迎语是视觉上的开场消息，不进入 CopilotKit message list，
          也不写入后端 history。只有初始历史已经判定且没有更早历史时才显示，
          防止它在分页加载过程中插到真实历史时间线中间。 */}
      <div className="keeya-main-chat-welcome min-w-0 text-[14px]">
        {stateRef.current.welcomeMessage}
      </div>
    </div>
  );
}

/**
 * 让 Main Chat 的滚动插槽在整个会话生命周期中保持稳定引用。
 * 这样分页提示、上拉加载和滚动容器监听只会更新读取到的最新状态，
 * 不会因为父组件在 streaming 过程中频繁重渲染而把整棵滚动树卸载重建。
 */
export function useStableMainChatScrollViewSlot(
  state: StableMainChatScrollViewSlotState,
  displayName: string,
): ComponentType<CopilotChatScrollViewProps> {
  const stateRef = useRef(state);
  const stateSubscriptionRef =
    useRef<StableMainChatScrollViewStateSubscription | null>(null);
  if (stateSubscriptionRef.current === null) {
    stateSubscriptionRef.current = createMainChatScrollViewStateSubscription();
  }
  /**
   * 中文注释：稳定插槽组件内部不再通过 props 逐层透传分页状态，
   * 而是每次 render 先把最新状态写入 ref，再让插槽在渲染期按需读取。
   * 这样既能拿到最新的 hasMore / loading 状态，也不会改变插槽组件函数引用。
   */
  stateRef.current = state;
  useEffect(() => {
    // 中文注释：ScrollView slot 的组件类型保持稳定后，CopilotKit 不一定会因父组件
    // ref 内容变化而重新渲染 slot。这里用一个极小的版本订阅通知 slot 重新读取 ref，
    // 让历史恢复完成、分页 loading 和欢迎语显示状态都能及时反映到滚动流内。
    notifyMainChatScrollViewStateSubscribers(stateSubscriptionRef);
  });
  const slotRef = useRef<ComponentType<CopilotChatScrollViewProps> | null>(null);

  if (slotRef.current === null) {
    const stateSubscription = stateSubscriptionRef.current;
    const ScrollViewSlot = function StableMainChatScrollViewSlot(
      scrollViewProps: CopilotChatScrollViewProps,
    ) {
      const InstantScrollView =
        CopilotChatView.ScrollView as unknown as ComponentType<InstantCopilotChatScrollViewProps>;
      useSyncExternalStore(
        stateSubscription.subscribe,
        stateSubscription.getSnapshot,
        stateSubscription.getServerSnapshot,
      );

      return (
        <InstantScrollView
          {...scrollViewProps}
          initial="instant"
          resize="instant"
          targetScrollTop={(defaultTargetScrollTop, { scrollElement }) =>
            resolveMainChatPrependTargetScrollTop(
              defaultTargetScrollTop,
              scrollElement,
              stateRef.current.historyPrependAnchorRef,
            )
          }
        >
          <StableMainChatHistoryTopAnchor stateRef={stateRef} />
          <StableMainChatWelcomeMessage stateRef={stateRef} />

          {scrollViewProps.children}
        </InstantScrollView>
      );
    };

    ScrollViewSlot.displayName = displayName;
    slotRef.current = ScrollViewSlot;
  }

  return slotRef.current;
}
