"use client";

import type { ApprovalTicketDetailResponseContract } from "@keeya/contracts";
import {
  CopilotChat,
  CopilotChatAssistantMessage,
  CopilotChatInput,
  CopilotChatUserMessage,
  type CopilotChatAssistantMessageProps,
  CopilotChatView,
  type CopilotChatUserMessageProps,
  type CopilotChatViewProps,
  useAgentContext,
  useFrontendTool,
} from "@copilotkit/react-core/v2";
import { useNavigate } from "react-router-dom";
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, type UIEvent } from "react";

import { useAuth } from "@/auth/auth-provider";
import { useChatAttachmentFailureState } from "@/components/copilot/chat-attachment-failure-state";
import { createChatAttachmentsConfig } from "@/components/copilot/chat-multimodal-config";
import { useChatSubmissionQueue } from "@/components/copilot/chat-submission-queue";
import { getCopilotUiCopy } from "@/components/copilot/copilot-ui-copy";
import {
  KeeyaAttachmentChips,
  KeeyaDropOverlay,
  KeeyaFailedAttachmentChips,
  KeeyaSuggestionList,
  KeeyaUserMessage,
  type CopilotUiCopy,
} from "@/components/copilot/keeya-copilot-composer";
import {
  buildMainChatQuickActions,
  type MainChatQuickAction,
} from "@/components/copilot/main-chat-quick-actions";
import {
  MAIN_CHAT_HISTORY_TOP_THRESHOLD_PX,
  shouldLoadOlderMainChatHistory,
} from "@/components/copilot/main-chat-history-pagination";
import { useStableComposerInputSlot } from "@/components/copilot/stable-composer-input-slot";
import { useStableMainChatScrollViewSlot } from "@/components/copilot/stable-main-chat-scroll-view-slot";
import {
  MainChatTaskActionCard,
  type MainChatTaskActionCopy,
} from "@/components/copilot/main-chat-task-action-card";
import {
  MainChatApprovalSubmitCardController,
  type MainChatApprovalSubmitCardCopy,
} from "@/components/copilot/main-chat-approval-submit-card";
import {
  MainChatReportResultCard,
} from "@/components/copilot/main-chat-report-result-card";
import { useMainChatRunResult } from "@/components/copilot/use-main-chat-run-result";
import { useTranslations } from "@/i18n/i18n-provider";
import { getMessagesForLocale } from "@/i18n/messages";
import { detectMainChatClientPlatform } from "@/lib/copilot-client-platform";
import { submitMainChatApprovalSubmitCard } from "@/lib/approval-submit-api";
import { resolveMainChatApprovalDetail } from "@/lib/main-chat-approval-detail-cache";
import { buildApprovalDetailHref, type MainChatApprovalSubmitEntry } from "@/lib/main-chat-approval-submit-card";
import type { MainChatTaskActionEntry } from "@/lib/main-chat-run-result";
import type { MainChatReportResultEntry } from "@/lib/main-chat-report-result-card";
import {
  useMainChatHistoryRestore,
  type MainChatHistoryPrependAnchor,
} from "@/components/copilot/use-main-chat-history-restore";
import type { MainChatViewModel } from "@/lib/workspace-runtime";

const AGENT_ID = "default";
const THREAD_ID = "keeya-main-chat";

type MainChatCopilotProps = {
  viewModel: MainChatViewModel;
};

export function MainChatCopilot({ viewModel }: MainChatCopilotProps) {
  const { authContext } = useAuth();
  const navigate = useNavigate();
  const tTaskAction = useTranslations("mainChat.taskAction");
  const tApprovalSubmit = useTranslations("mainChat.approvalSubmit");
  const invoiceCheckerReasonMessages = getMessagesForLocale(viewModel.locale).invoice_checker_reason;
  const clientPlatform = detectMainChatClientPlatform();
  const historyPrependAnchorRef = useRef<MainChatHistoryPrependAnchor | null>(null);
  const scrollElementRef = useRef<HTMLElement | null>(null);
  const {
    clearFailedAttachment,
    clearFailureForSuccessfulUpload,
    failedAttachments,
    registerFailedAttachment,
  } = useChatAttachmentFailureState();
  /**
   *    * 聊天 UI 文案语言直接跟随页面 locale，而不是再从 agent context 里的公司画像反推。
   * 这样删掉 workspace context 专用接口后，界面语言与 runtime 请求头仍保持同一来源。
   */
  const copy = getCopilotUiCopy(viewModel.locale);
  const taskActionCopy = useMemo(
    () => buildMainChatTaskActionCopy(tTaskAction),
    [tTaskAction],
  );
  const approvalSubmitCopy = useMemo(
    () => buildMainChatApprovalSubmitCopy(tApprovalSubmit, invoiceCheckerReasonMessages),
    [invoiceCheckerReasonMessages, tApprovalSubmit],
  );
  const quickActions = useMemo(
    () => buildMainChatQuickActions(viewModel.suggestions),
    [viewModel.suggestions],
  );
  const attachmentsConfig = useMemo(
    () =>
      createChatAttachmentsConfig({
        authContext,
        onUploadFailed: registerFailedAttachment,
        onUploadSucceeded: clearFailureForSuccessfulUpload,
        unsupportedMessage: copy.composer.unsupportedAttachmentMessage,
      }),
    [
      authContext,
      clearFailureForSuccessfulUpload,
      copy.composer.unsupportedAttachmentMessage,
      registerFailedAttachment,
    ],
  );
  const {
    cancelHistoryPrependProtection,
    hasOlderHistory,
    historyRestoreStatus,
    isLoadingOlderHistory,
    loadOlderHistory,
  } =
    useMainChatHistoryRestore({
      agentId: AGENT_ID,
      clientPlatform,
      prependAnchorRef: historyPrependAnchorRef,
      threadId: THREAD_ID,
    });
  const {
    approvalSubmitEntries,
    dismissTaskActionEntry,
    reportResultEntries,
    taskActionEntry,
  } = useMainChatRunResult({
    agentId: AGENT_ID,
    threadId: THREAD_ID,
  });
  const handleOpenTaskAction = useCallback(
    (entry: MainChatTaskActionEntry) => {
      navigate(entry.primaryHref);
    },
    [navigate],
  );
  useEffect(() => {
    const handleInternalReportLinkClick = (event: MouseEvent) => {
      const internalHref = normalizeMainChatInternalReportHref(event);
      if (!internalHref) {
        return;
      }

      // AI 编辑注释：CopilotKit Markdown 会给链接加 target="_blank"，且消息
      // DOM 可能由内部滚动/虚拟化节点承载。Main Chat 挂载期间在 document capture
      // 层只拦截 Reports 站内链接，保证用户普通点击时留在当前标签；外部链接和修饰键点击不受影响。
      event.preventDefault();
      event.stopPropagation();
      navigate(internalHref);
    };

    document.addEventListener("click", handleInternalReportLinkClick, true);
    return () => {
      document.removeEventListener("click", handleInternalReportLinkClick, true);
    };
  }, [navigate]);
  const handleSubmitApprovalCard = useCallback(
    async (entry: MainChatApprovalSubmitEntry) => {
      const response = await submitMainChatApprovalSubmitCard(entry);
      const approvalTicketId = response.ticket.id;

      return {
        approvalDetailHref: buildApprovalDetailHref(
          approvalTicketId,
          authContext?.actor.role,
          response.ticket.status,
        ),
        approvalTicketId,
        // AI 编辑注释：提交响应同时带 status 和 current_node。
        // Main Chat badge 优先展示 current_node，让用户看到“当前轮到哪个审批节点处理”。
        resultCurrentNode: response.ticket.current_node ?? null,
        resultStatus: response.ticket.status || response.result_status,
      };
    },
    [authContext?.actor.role],
  );
  const handleResolveApprovalTicket = useCallback(async (ticketId: string) => {
    const detail = await resolveMainChatApprovalDetail(ticketId);
    return detail;
  }, []);
  const handleOpenApprovalDetail = useCallback(
    (href: string) => {
      navigate(href);
    },
    [navigate],
  );
  const handleLocateOriginalApprovalCard = useCallback((anchorMessageId: string) => {
    locateMainChatApprovalCard(anchorMessageId);
  }, []);

  useAgentContext({
    description:
      "Keeya finance workspace context. Use this only for explanation and routing; do not treat chat text as business truth.",
    value: viewModel.agentContext,
  });

  useFrontendTool(
    {
      name: "openPendingQueue",
      description: "Navigate the user to the Pending queue for human actions.",
      handler: async () => {
        navigate("/app/pending");
        return { route: "/app/pending", status: "opened" };
      },
    },
    [navigate],
  );

  useFrontendTool(
    {
      name: "openReportCenter",
      description: "Navigate the user to the Reports artifact center.",
      handler: async () => {
        navigate("/app/artifacts/reports");
        return { route: "/app/artifacts/reports", status: "opened" };
      },
    },
    [navigate],
  );

  // 中文注释：公开版不注册 forecast 前端 tool。模型即使识别到预测/测算意图，
  // 也只能走后端的受控拒绝文案，不能通过 CopilotKit 直接打开已裁剪路由。

  const chatViewSlot = useStableMainChatViewSlot(
    {
      copy,
      failedAttachments,
      hasOlderHistory,
      historyRestoreStatus,
      historyPrependAnchorRef,
      scrollElementRef,
      isLoadingOlderHistory,
      onCancelHistoryPrependProtection: cancelHistoryPrependProtection,
      onDismissFailedAttachment: clearFailedAttachment,
      onDismissTaskAction: dismissTaskActionEntry,
      onLoadOlderHistory: loadOlderHistory,
      onLocateOriginalApprovalCard: handleLocateOriginalApprovalCard,
      onOpenTaskAction: handleOpenTaskAction,
      onOpenApprovalDetail: handleOpenApprovalDetail,
      onResolveApprovalTicket: handleResolveApprovalTicket,
      onSubmitApprovalCard: handleSubmitApprovalCard,
      quickActions,
      approvalApplicantDisplayName: resolveMainChatApprovalApplicantDisplayName(authContext),
      approvalSubmitCopy,
      approvalSubmitEntries,
      reportResultEntries,
      taskActionCopy,
      taskActionEntry,
      userDisplayName: viewModel.currentUser.displayName,
      welcomeMessage: viewModel.welcomeMessage,
    },
    "KeeyaMainChatViewSlot",
  );

  return (
    <CopilotChat
      agentId={AGENT_ID}
      attachments={attachmentsConfig}
      chatView={chatViewSlot}
      className="h-full"
      labels={{
        ...copy.labels,
        welcomeMessageText: viewModel.welcomeMessage,
      }}
      threadId={THREAD_ID}
      welcomeScreen={false}
    />
  );
}

type KeeyaMainChatViewProps = CopilotChatViewProps & {
  copy: CopilotUiCopy;
  failedAttachments: Parameters<typeof KeeyaFailedAttachmentChips>[0]["failedAttachments"];
  hasOlderHistory: boolean;
  historyPrependAnchorRef: {
    current: MainChatHistoryPrependAnchor | null;
  };
  historyRestoreStatus: ReturnType<typeof useMainChatHistoryRestore>["historyRestoreStatus"];
  scrollElementRef: {
    current: HTMLElement | null;
  };
  isLoadingOlderHistory: boolean;
  onCancelHistoryPrependProtection: () => void;
  onDismissFailedAttachment: (attachmentId: string) => void;
  onDismissTaskAction: () => void;
  onLoadOlderHistory: (scrollElement: HTMLElement | null) => void;
  onLocateOriginalApprovalCard: (anchorMessageId: string) => void;
  onOpenApprovalDetail: (href: string) => void;
  onOpenTaskAction: (entry: MainChatTaskActionEntry) => void;
  onResolveApprovalTicket: (ticketId: string) => Promise<ApprovalTicketDetailResponseContract | null>;
  onSubmitApprovalCard: (entry: MainChatApprovalSubmitEntry) => Promise<{
    approvalDetailHref?: string;
    approvalTicketId?: string;
    resultCurrentNode?: string | null;
    resultStatus: string;
  }>;
  approvalApplicantDisplayName: string | null;
  quickActions: MainChatQuickAction[];
  approvalSubmitCopy: MainChatApprovalSubmitCardCopy;
  approvalSubmitEntries: readonly MainChatApprovalSubmitEntry[];
  reportResultEntries: readonly MainChatReportResultEntry[];
  taskActionCopy: MainChatTaskActionCopy;
  taskActionEntry: MainChatTaskActionEntry | null;
  userDisplayName: string;
  welcomeMessage: string;
};

type StableMainChatViewSlotState = Omit<
  KeeyaMainChatViewProps,
  keyof CopilotChatViewProps
>;
type StableMainChatViewStateListener = () => void;
type StableMainChatViewStateSubscription = {
  getServerSnapshot: () => number;
  getSnapshot: () => number;
  notify: () => void;
  subscribe: (listener: StableMainChatViewStateListener) => () => void;
};

function createMainChatViewStateSubscription(): StableMainChatViewStateSubscription {
  let stateVersion = 0;
  const listeners = new Set<StableMainChatViewStateListener>();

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

function notifyMainChatViewStateSubscribers(
  subscriptionRef: { current: StableMainChatViewStateSubscription | null },
) {
  subscriptionRef.current?.notify();
}

/**
 * 中文注释：CopilotChat 会把 `chatView` 这个 slot 当作组件类型来渲染。
 * 如果这里在每次父组件 render 时都传一个新的匿名函数，CopilotKit 会把整个
 * Main Chat 视图树卸载再重建，真实滚动容器也会随之换成新 DOM，导致历史补页时
 * 无论我们怎样修 scrollTop 都会失效。这里把最外层 chatView slot 稳定下来，
 * 只通过 ref 读取最新业务状态，避免分页 loading / task 卡片更新把滚动根节点整棵重挂。
 */
function useStableMainChatViewSlot(
  state: StableMainChatViewSlotState,
  displayName: string,
): typeof CopilotChatView {
  const stateRef = useRef(state);
  const stateSubscriptionRef =
    useRef<StableMainChatViewStateSubscription | null>(null);
  if (stateSubscriptionRef.current === null) {
    stateSubscriptionRef.current = createMainChatViewStateSubscription();
  }
  stateRef.current = state;
  useEffect(() => {
    // 中文注释：chatView slot 自身为了保住滚动根节点而保持固定组件引用。
    // 因此父级 hook 状态变化不会天然传进 slot；这里用版本订阅让 slot
    // 在不重挂 DOM 的前提下重新读取 ref，确保欢迎语、分页状态和任务卡片及时刷新。
    notifyMainChatViewStateSubscribers(stateSubscriptionRef);
  });
  const slotRef = useRef<typeof CopilotChatView | null>(null);

  if (slotRef.current === null) {
    const stateSubscription = stateSubscriptionRef.current;
    const StableMainChatViewSlot = function StableMainChatViewSlot(
      props: CopilotChatViewProps,
    ) {
      useSyncExternalStore(
        stateSubscription.subscribe,
        stateSubscription.getSnapshot,
        stateSubscription.getServerSnapshot,
      );
      const latestState = stateRef.current;

      return <KeeyaMainChatView {...props} {...latestState} />;
    };

    StableMainChatViewSlot.displayName = displayName;
    slotRef.current = StableMainChatViewSlot as unknown as typeof CopilotChatView;
  }

  return slotRef.current;
}

function KeeyaMainChatView({
  attachments,
  className,
  copy,
  dragOver,
  failedAttachments,
  hasOlderHistory,
  historyPrependAnchorRef,
  historyRestoreStatus,
  isLoadingOlderHistory,
  // 中文注释：这里显式把 prop 重命名为局部 `cancelHistoryPrependProtection`。
  // `handleSubmitLatestMessage` 需要在“用户发新消息”时同步取消历史补页保护态；
  // 如果只解构出原 prop 名而后面误用局部变量名，运行时就会在 `/app/chat`
  // 直接抛 `ReferenceError`，表现为登录后回到 Main Chat 整页白屏。
  onCancelHistoryPrependProtection: cancelHistoryPrependProtection,
  onDismissTaskAction,
  onDragLeave,
  onDragOver,
  onDismissFailedAttachment,
  onDrop,
  onLoadOlderHistory,
  onLocateOriginalApprovalCard,
  onOpenApprovalDetail,
  onOpenTaskAction,
  onResolveApprovalTicket,
  onSubmitApprovalCard,
  onRemoveAttachment,
  onSelectSuggestion,
  quickActions,
  approvalApplicantDisplayName,
  approvalSubmitCopy,
  approvalSubmitEntries,
  reportResultEntries,
  scrollElementRef,
  suggestionLoadingIndexes,
  suggestions: _runtimeSuggestions,
  taskActionCopy,
  taskActionEntry,
  userDisplayName,
  welcomeMessage,
  ...props
}: KeeyaMainChatViewProps) {
  const hasAttachments = (attachments?.length ?? 0) > 0;
  const hasUploadingAttachment =
    attachments?.some((attachment) => attachment.status === "uploading") ?? false;
  const lastScrollTopRef = useRef<number | null>(null);
  const pendingHistoryLoadFrameRef = useRef(0);
  const [hasHistoryScrollIntent, setHasHistoryScrollIntent] = useState(false);
  const handleHistoryScrollIntent = useCallback(() => {
    setHasHistoryScrollIntent(true);
  }, []);
  const handleHistoryScrollCapture = useCallback(
    (event: UIEvent<HTMLElement>) => {
      const scrollTarget = event.target;
      if (!(scrollTarget instanceof HTMLElement)) {
        return;
      }

      scrollElementRef.current = scrollTarget;
      const previousScrollTop = lastScrollTopRef.current;
      lastScrollTopRef.current = scrollTarget.scrollTop;
      const isScrollingUp =
        previousScrollTop !== null && scrollTarget.scrollTop < previousScrollTop;

      // 中文注释：Main Chat 的真实滚动节点在 CopilotKit 内部 ScrollView 里，
      // 外层容器本身不滚动。这里用 `onScrollCapture` 在父层统一截获子滚动事件，
      // 这样即便内部实现替换了具体 DOM 结构，也仍能在用户滚到顶部时稳定触发补页。
      if (
        previousScrollTop === null ||
        isScrollingUp ||
        scrollTarget.scrollTop <= MAIN_CHAT_HISTORY_TOP_THRESHOLD_PX
      ) {
        handleHistoryScrollIntent();
      }
      if (isScrollingUp && shouldLoadOlderMainChatHistory(scrollTarget)) {
        if (pendingHistoryLoadFrameRef.current !== 0) {
          return;
        }

        /**
         * 中文注释：顶部自动补页不能在 capture 阶段立刻执行。
         * CopilotKit 自身会在同一个 scroll 事件的后续阶段更新 stick-to-bottom 状态；
         * 如果我们太早 prepend，第三方滚动器仍会以为“用户还锁在底部”，随后把视口吸回最新消息。
         * 这里延后一帧再发起补页，让底层先完成滚动状态结算。
         */
        pendingHistoryLoadFrameRef.current = window.requestAnimationFrame(() => {
          pendingHistoryLoadFrameRef.current = 0;
          onLoadOlderHistory(scrollTarget);
        });
      }
    },
    [handleHistoryScrollIntent, onLoadOlderHistory, scrollElementRef],
  );
  const handleSubmitLatestMessage = useCallback(
    (value: string) => {
      if (!props.onSubmitMessage) {
        return;
      }

      /**
       * 中文注释：用户主动发起一条新问题时，意图已经从“回看旧历史”切换成“跟随当前会话”。
       * 这里先清掉历史 prepend 专用锚点，避免后续 assistant streaming 仍被旧锚点锁住；
       * 同时把真实聊天滚动容器推回到底部，借由一次向下滚动把 CopilotKit 的
       * stick-to-bottom 锁重新打开，这样后续新增回答 chunk 就会继续顺着答案自动下滚。
       */
      cancelHistoryPrependProtection();
      historyPrependAnchorRef.current = null;
      const scrollElement = scrollElementRef.current;
      if (scrollElement) {
        scrollElement.scrollTop = scrollElement.scrollHeight;
        window.requestAnimationFrame(() => {
          if (!scrollElement.isConnected) {
            return;
          }
          scrollElement.scrollTop = scrollElement.scrollHeight;
        });
      }

      props.onSubmitMessage(value);
    },
    [cancelHistoryPrependProtection, historyPrependAnchorRef, props, scrollElementRef],
  );
  /**
   *    * 主聊天里的所有正文提交都要先进入同一个串行提交 hook，
   * 这样输入框发送、Enter 提交、以及自动续发都会遵守“上一条完成后再处理下一条”。
   */
  const { queuedSubmissions, removeQueuedSubmission, submitOrQueue } =
    useChatSubmissionQueue({
      isRunning: Boolean(props.isRunning),
      onSubmitMessage: handleSubmitLatestMessage,
    });
  /**
   *    * 快捷建议如果直接走原始回调，会绕过输入框排队机制并发打到 agent。
   * 因此这里优先把建议正文也收口到同一个串行入口里，只有取不到正文时才回退。
   */
  const handleSelectSuggestion = useCallback<
    NonNullable<CopilotChatViewProps["onSelectSuggestion"]>
  >(
    (suggestion, index) => {
      if (typeof suggestion.message === "string" && suggestion.message.trim()) {
        submitOrQueue(suggestion.message, suggestion.title);
        return;
      }

      onSelectSuggestion?.(suggestion, index);
    },
    [onSelectSuggestion, submitOrQueue],
  );

  const messageViewSlot = useMemo<CopilotChatViewProps["messageView"]>(
    () => {
      const approvalSubmitEntriesByMessageId = new Map(
        approvalSubmitEntries.map((entry) => [entry.anchorMessageId, entry] as const),
      );
      const reportResultEntriesByMessageId = new Map(
        reportResultEntries.map((entry) => [entry.anchorMessageId, entry] as const),
      );

      function UserMessageSlot(userMessageProps: CopilotChatUserMessageProps) {
        return (
          <KeeyaUserMessage
            copy={copy}
            showAvatar={false}
            userDisplayName={userDisplayName}
            {...userMessageProps}
          />
        );
      }

      UserMessageSlot.displayName = "KeeyaUserMessageSlot";

      function AssistantMessageSlot(
        assistantMessageProps: CopilotChatAssistantMessageProps,
      ) {
        const shouldRenderTaskAction =
          taskActionEntry?.anchorMessageId === assistantMessageProps.message.id;
        // AI 编辑注释：审批卡是每条 assistant 回复自己的历史反馈。
        // 这里按当前 message.id 精确查找卡片，避免后续追问产生的新 run result
        // 把旧审批卡从原对话位置挪走或覆盖。
        const approvalSubmitEntry =
          typeof assistantMessageProps.message.id === "string"
            ? approvalSubmitEntriesByMessageId.get(assistantMessageProps.message.id)
            : undefined;
        const reportResultEntry =
          typeof assistantMessageProps.message.id === "string"
            ? reportResultEntriesByMessageId.get(assistantMessageProps.message.id)
            : undefined;

        return (
          <>
            <CopilotChatAssistantMessage
              {...assistantMessageProps}
              className="keeya-main-chat-assistant-message"
              markdownRenderer="keeya-main-chat-assistant-markdown"
              toolbar="keeya-main-chat-assistant-toolbar"
            />
            {shouldRenderTaskAction && taskActionEntry ? (
              <MainChatTaskActionCard
                copy={taskActionCopy}
                entry={taskActionEntry}
                onDismiss={onDismissTaskAction}
                onOpen={onOpenTaskAction}
              />
            ) : null}
            {approvalSubmitEntry ? (
              <MainChatApprovalSubmitCardController
                applicantDisplayName={approvalApplicantDisplayName}
                copy={approvalSubmitCopy}
                entry={approvalSubmitEntry}
                onLocateOriginalCard={onLocateOriginalApprovalCard}
                onOpenApprovalDetail={onOpenApprovalDetail}
                onResolveApprovalTicket={onResolveApprovalTicket}
                onSubmit={onSubmitApprovalCard}
              />
            ) : null}
            {reportResultEntry ? (
              <MainChatReportResultCard entry={reportResultEntry} />
            ) : null}
          </>
        );
      }

      AssistantMessageSlot.displayName = "KeeyaAssistantMessageSlot";

      return {
        // 中文注释：待处理入口跟随产生该 RUN_FINISHED.result 的 assistant message 渲染，
        // 普通聊天和报告回复即使后续完成，也不会把 OCR 任务卡误挂到新消息下。
        assistantMessage:
          AssistantMessageSlot as unknown as typeof CopilotChatAssistantMessage,
        className: "keeya-main-chat-message-list",
        userMessage: UserMessageSlot as unknown as typeof CopilotChatUserMessage,
      };
    },
    [
      copy,
      approvalSubmitCopy,
      approvalSubmitEntries,
      reportResultEntries,
      onDismissTaskAction,
      onLocateOriginalApprovalCard,
      onOpenApprovalDetail,
      onOpenTaskAction,
      onResolveApprovalTicket,
      onSubmitApprovalCard,
      taskActionCopy,
      taskActionEntry,
      userDisplayName,
    ],
  );

  const inputSlot = useStableComposerInputSlot(
    {
      copy,
      hasAttachments,
      hasUploadingAttachment,
      onQueueMessage: submitOrQueue,
      onRemoveQueuedSubmission: removeQueuedSubmission,
      queuedSubmissions,
    },
    "KeeyaComposerInputSlot",
  );
  const scrollViewSlot = useStableMainChatScrollViewSlot(
    {
      copy,
      hasOlderHistory,
      hasHistoryScrollIntent,
      historyRestoreStatus,
      historyPrependAnchorRef,
      isLoadingOlderHistory,
      onHistoryScrollIntent: handleHistoryScrollIntent,
      onLoadOlderHistory,
      scrollElementRef,
      welcomeMessage,
    },
    "KeeyaMainChatScrollViewSlot",
  );

  return (
    <CopilotChatView
      {...props}
      attachments={attachments}
      input={inputSlot as unknown as typeof CopilotChatInput}
      messageView={messageViewSlot}
      onRemoveAttachment={onRemoveAttachment}
      scrollView={scrollViewSlot as unknown as typeof CopilotChatView.ScrollView}
      welcomeScreen={false}
    >
      {({ input, scrollView }) => (
        <div
          className={[
            "keeya-main-chat relative flex h-full min-h-0 flex-col",
            className ?? "",
          ].join(" ")}
          data-copilot-running={props.isRunning ? "true" : "false"}
          data-testid="copilot-chat"
        >
          {/* AI 编辑注释：滚动宿主需要占满整块 Main Chat 画布，让浏览器滚动条贴到对话区域右侧边界。
              消息内容的阅读宽度改由 `.keeya-main-chat-message-list` 约束，避免大屏下正文被拉得过宽。 */}
          <section
            className="keeya-main-chat-scroll flex min-h-0 flex-1 overflow-hidden"
            onScrollCapture={handleHistoryScrollCapture}
          >
            {scrollView}
          </section>

          <section
            className="keeya-main-chat-composer keeya-main-chat-rail relative z-30 w-full shrink-0"
            onDragLeave={onDragLeave}
            onDragOver={onDragOver}
            onDrop={onDrop}
          >
            {dragOver ? <KeeyaDropOverlay /> : null}

            <div className="overflow-hidden rounded-[8px] border border-[#d6e0ec] bg-white shadow-[0_18px_54px_rgba(58,78,112,0.14)]">
              <KeeyaFailedAttachmentChips
                copy={copy}
                failedAttachments={failedAttachments}
                onDismissAttachment={onDismissFailedAttachment}
              />

              {hasAttachments ? (
                <KeeyaAttachmentChips
                  attachments={attachments ?? []}
                  copy={copy}
                  onRemoveAttachment={onRemoveAttachment}
                />
              ) : null}

              <div>{input}</div>

              {quickActions.length > 0 ? (
                <div className="border-t border-[#eef2f7] px-4 py-2">
                  <KeeyaSuggestionList
                    onSelectSuggestion={handleSelectSuggestion}
                    suggestionLoadingIndexes={suggestionLoadingIndexes}
                    suggestions={quickActions}
                  />
                </div>
              ) : null}
            </div>
          </section>
        </div>
      )}
    </CopilotChatView>
  );
}

function normalizeMainChatInternalReportHref(event: MouseEvent) {
  if (
    event.defaultPrevented ||
    event.button !== 0 ||
    event.altKey ||
    event.ctrlKey ||
    event.metaKey ||
    event.shiftKey
  ) {
    return null;
  }

  const target = event.target;
  if (!(target instanceof Element)) {
    return null;
  }

  const anchor = target.closest("a[href]");
  if (!(anchor instanceof HTMLAnchorElement)) {
    return null;
  }

  const rawHref = anchor.getAttribute("href");
  if (!rawHref) {
    return null;
  }

  try {
    const url = new URL(rawHref, window.location.origin);
    if (url.origin !== window.location.origin) {
      return null;
    }

    const appHref = `${url.pathname}${url.search}${url.hash}`;
    return appHref === "/app/artifacts/reports" ||
      appHref.startsWith("/app/artifacts/reports/")
      ? appHref
      : null;
  } catch {
    return null;
  }
}

function buildMainChatTaskActionCopy(t: (key: string) => string): MainChatTaskActionCopy {
  // 中文注释：Main Chat 卡片只组装展示文案，不把 action/reason code
  // 解释成业务状态，也不改变后端 action token 的消费规则。
  return {
    actionDescriptions: {
      approve_request: t("actionDescriptions.approve_request"),
      confirm_fields: t("actionDescriptions.confirm_fields"),
      contact_admin: t("actionDescriptions.contact_admin"),
      correct_classification: t("actionDescriptions.correct_classification"),
      mark_invalid: t("actionDescriptions.mark_invalid"),
      resolve_duplicate: t("actionDescriptions.resolve_duplicate"),
      return_for_supplement: t("actionDescriptions.return_for_supplement"),
      review_report_warning: t("actionDescriptions.review_report_warning"),
      upload_materials: t("actionDescriptions.upload_materials"),
      upload_missing_file: t("actionDescriptions.upload_missing_file"),
    },
    actionDirectionLabel: t("actionDirectionLabel"),
    businessResultNotGenerated: t("businessResultNotGenerated"),
    dismissLabel: t("dismissLabel"),
    fallbackActionDescription: t("fallbackActionDescription"),
    fallbackReasonDescription: t("fallbackReasonDescription"),
    fallbackSummary: t("fallbackSummary"),
    fieldLabels: {
      actionFailure: t("fieldLabels.actionFailure"),
      job: t("fieldLabels.job"),
      reason: t("fieldLabels.reason"),
      status: t("fieldLabels.status"),
      verification: t("fieldLabels.verification"),
    },
    markInvalidDescription: t("markInvalidDescription"),
    primaryOpenPending: t("primaryOpenPending"),
    primaryOpenTask: t("primaryOpenTask"),
    reasonDescriptions: {
      NON_VOUCHER_DOCUMENT: t("reasonDescriptions.NON_VOUCHER_DOCUMENT"),
      OCR_CORE_FIELDS_INSUFFICIENT: t("reasonDescriptions.OCR_CORE_FIELDS_INSUFFICIENT"),
      verifier_unavailable: t("reasonDescriptions.verifier_unavailable"),
    },
    statusDescriptions: {
      FAIL: t("statusDescriptions.FAIL"),
      PASS: t("statusDescriptions.PASS"),
      WARN: t("statusDescriptions.WARN"),
      cancelled: t("statusDescriptions.cancelled"),
      expired: t("statusDescriptions.expired"),
      failed: t("statusDescriptions.failed"),
      forbidden: t("statusDescriptions.forbidden"),
      pending: t("statusDescriptions.pending"),
      queued: t("statusDescriptions.queued"),
      requires_user_action: t("statusDescriptions.requires_user_action"),
      running: t("statusDescriptions.running"),
      succeeded: t("statusDescriptions.succeeded"),
      token_expired: t("statusDescriptions.token_expired"),
      validation_error: t("statusDescriptions.validation_error"),
      version_mismatch: t("statusDescriptions.version_mismatch"),
      wrong_actor: t("statusDescriptions.wrong_actor"),
    },
    title: t("title"),
  };
}

function buildMainChatApprovalSubmitCopy(
  t: (key: string) => string,
  invoiceCheckerReason: MainChatApprovalSubmitCardCopy["invoiceCheckerReason"],
): MainChatApprovalSubmitCardCopy {
  // 中文注释：审批提交卡的文案全部来自 i18n；组件只消费 copy 对象，
  // 避免在 Main Chat 对话流里散落硬编码按钮、状态或风险说明。
  return {
    accountStatusLabels: {
      account_changed: t("accountStatusLabels.account_changed"),
      identified: t("accountStatusLabels.identified"),
      missing: t("accountStatusLabels.missing"),
      pending: t("accountStatusLabels.pending"),
      unknown: t("accountStatusLabels.unknown"),
      unverified: t("accountStatusLabels.unverified"),
      verified: t("accountStatusLabels.verified"),
    },
    accountStatusFallback: t("accountStatusFallback"),
    cancel: t("cancel"),
    cardStatusLabels: {
      draft: t("cardStatusLabels.draft"),
      forbidden: t("cardStatusLabels.forbidden"),
      ocr_failed: t("cardStatusLabels.ocr_failed"),
      ocr_pending: t("cardStatusLabels.ocr_pending"),
      ocr_pending_confirmation: t("cardStatusLabels.ocr_pending_confirmation"),
      stale: t("cardStatusLabels.stale"),
      submit_failed: t("cardStatusLabels.submit_failed"),
      submitted: t("cardStatusLabels.submitted"),
    },
    confirmSubmit: t("confirmSubmit"),
    confirmTitle: t("confirmTitle"),
    descriptionLabels: {
      // AI 编辑注释：Main Chat 卡片类型由 mapper 归一化，copy builder 必须提供
      // customer_collection 的正式文案，否则回款卡会在运行时渲染 i18n key。
      customer_collection: t("descriptionLabels.customer_collection"),
      expense_claim: t("descriptionLabels.expense_claim"),
      service_purchase_request: t("descriptionLabels.service_purchase_request"),
    },
    detailLink: t("detailLink"),
    duplicateNoticeDescription: t("duplicateNoticeDescription"),
    duplicateNoticeTitle: t("duplicateNoticeTitle"),
    duplicateSummaryLabels: {
      amount: t("duplicateSummaryLabels.amount"),
      applicant: t("duplicateSummaryLabels.applicant"),
      evidenceCount: t("duplicateSummaryLabels.evidenceCount"),
      status: t("duplicateSummaryLabels.status"),
      uploadedFile: t("duplicateSummaryLabels.uploadedFile"),
    },
    evidenceColumnLabels: {
      fields: t("evidenceColumnLabels.fields"),
      source: t("evidenceColumnLabels.source"),
      status: t("evidenceColumnLabels.status"),
    },
    evidenceDetailLabels: {
      amount: t("evidenceDetailLabels.amount"),
      date: t("evidenceDetailLabels.date"),
      merchant: t("evidenceDetailLabels.merchant"),
      name: t("evidenceDetailLabels.name"),
      type: t("evidenceDetailLabels.type"),
    },
    evidenceFieldLabels: {
      amount_ttc: t("evidenceFieldLabels.amount_ttc"),
      category_id: t("evidenceFieldLabels.category_id"),
      confirmation_status: t("evidenceFieldLabels.confirmation_status"),
      currency: t("evidenceFieldLabels.currency"),
      document_type: t("evidenceFieldLabels.document_type"),
      invoice_date: t("evidenceFieldLabels.invoice_date"),
      invoice_number: t("evidenceFieldLabels.invoice_number"),
      pcg_account: t("evidenceFieldLabels.pcg_account"),
      supplier_name: t("evidenceFieldLabels.supplier_name"),
      verification_status: t("evidenceFieldLabels.verification_status"),
    },
    evidenceReviewActionsTitle: t("evidenceReviewActionsTitle"),
    evidenceReviewClose: t("evidenceReviewClose"),
    evidenceReviewDescription: t("evidenceReviewDescription"),
    evidenceReviewEmpty: t("evidenceReviewEmpty"),
    evidenceReviewFieldsTitle: t("evidenceReviewFieldsTitle"),
    evidenceReviewOpen: t("evidenceReviewOpen"),
    evidenceReviewSave: t("evidenceReviewSave"),
    evidenceReviewSaving: t("evidenceReviewSaving"),
    evidenceReviewError: t("evidenceReviewError"),
    evidenceReviewRisksTitle: t("evidenceReviewRisksTitle"),
    evidenceReviewReasonLabels: {
      missingAmount: t("evidenceReviewReasonLabels.missingAmount"),
      missingCurrency: t("evidenceReviewReasonLabels.missingCurrency"),
      missingInvoiceDate: t("evidenceReviewReasonLabels.missingInvoiceDate"),
      missingSupplier: t("evidenceReviewReasonLabels.missingSupplier"),
      reviewRequired: t("evidenceReviewReasonLabels.reviewRequired"),
    },
    invoiceCheckerReason,
    evidenceReviewTitle: t("evidenceReviewTitle"),
    evidenceDescription: t("evidenceDescription"),
    evidenceTitle: t("evidenceTitle"),
    fieldEmptyValue: t("fieldEmptyValue"),
    fieldLabels: {
      amount: t("fieldLabels.amount"),
      applicant: t("fieldLabels.applicant"),
      customer: t("fieldLabels.customer"),
      expectedPaymentDate: t("fieldLabels.expectedPaymentDate"),
      expenseDate: t("fieldLabels.expenseDate"),
      paymentAccount: t("fieldLabels.paymentAccount"),
      supplier: t("fieldLabels.supplier"),
    },
    locateOriginalCard: t("locateOriginalCard"),
    noSubmitAction: t("noSubmitAction"),
    riskIntro: t("riskIntro"),
    resultStatusLabels: {
      accepted: t("resultStatusLabels.accepted"),
      department_review: t("resultStatusLabels.department_review"),
      finance_review: t("resultStatusLabels.finance_review"),
      owner_review: t("resultStatusLabels.owner_review"),
      pending_department_head: t("resultStatusLabels.pending_department_head"),
      pending_finance: t("resultStatusLabels.pending_finance"),
      pending_owner: t("resultStatusLabels.pending_owner"),
    },
    stateDescriptions: {
      draft: t("stateDescriptions.draft"),
      forbidden: t("stateDescriptions.forbidden"),
      ocr_failed: t("stateDescriptions.ocr_failed"),
      ocr_pending: t("stateDescriptions.ocr_pending"),
      ocr_pending_confirmation: t("stateDescriptions.ocr_pending_confirmation"),
      stale: t("stateDescriptions.stale"),
      submit_failed: t("stateDescriptions.submit_failed"),
      submitted: t("stateDescriptions.submitted"),
    },
    statusLabels: {
      confirmed: t("statusLabels.confirmed"),
      failed: t("statusLabels.failed"),
      hint: t("statusLabels.hint"),
      needs_review: t("statusLabels.needs_review"),
      pending: t("statusLabels.pending"),
      processing: t("statusLabels.processing"),
      recognized: t("statusLabels.recognized"),
      unknown: t("statusLabels.unknown"),
    },
    submitApproval: t("submitApproval"),
    submitting: t("submitting"),
    ticketTitleFallbacks: {
      customer_collection: t("ticketTitleFallbacks.customer_collection"),
      expense_claim: t("ticketTitleFallbacks.expense_claim"),
      service_purchase_request: t("ticketTitleFallbacks.service_purchase_request"),
    },
    ticketTypeLabels: {
      customer_collection: t("ticketTypeLabels.customer_collection"),
      expense_claim: t("ticketTypeLabels.expense_claim"),
      service_purchase_request: t("ticketTypeLabels.service_purchase_request"),
    },
  };
}

function resolveMainChatApprovalApplicantDisplayName(
  authContext: ReturnType<typeof useAuth>["authContext"],
) {
  // 中文注释：审批提交卡中的申请人来自已缓存的 `/auth/context`，不能从 OCR
  // 或聊天文本推断。这里只做展示名兜底，不重新请求接口，也不改变后端申请人校验。
  return (
    authContext?.user.name?.trim()
    || authContext?.user.email?.trim()
    || authContext?.actor.id
    || null
  );
}

function locateMainChatApprovalCard(anchorMessageId: string) {
  const candidates = document.querySelectorAll<HTMLElement>(
    "[data-keeya-approval-card-anchor]",
  );
  const target = Array.from(candidates).find(
    (candidate) => candidate.dataset.keeyaApprovalCardAnchor === anchorMessageId,
  );
  if (!target) {
    return;
  }

  // AI 编辑注释：重复上传提示卡只在用户主动点击“定位到原审批卡”时滚动。
  // 这里不修改审批卡业务状态，只用 DOM 锚点滚动和短暂高亮帮助用户回到
  // 当前会话中已经存在的原始审批卡；找不到锚点时渲染层本就不会显示按钮。
  target.scrollIntoView({ behavior: "smooth", block: "center" });
  target.dataset.keeyaHighlight = "true";
  window.setTimeout(() => {
    if (target.isConnected) {
      delete target.dataset.keeyaHighlight;
    }
  }, 2800);
}
