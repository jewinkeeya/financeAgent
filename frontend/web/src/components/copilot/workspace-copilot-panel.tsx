"use client";

import {
  CopilotChat,
  CopilotChatInput,
  CopilotChatUserMessage,
  CopilotChatView,
  type CopilotChatUserMessageProps,
  type CopilotChatViewProps,
  useAgentContext,
  useFrontendTool,
} from "@copilotkit/react-core/v2";
import { useNavigate } from "react-router-dom";
import { useLocale } from "@/i18n/i18n-provider";
import { useMemo } from "react";

import { useAuth } from "@/auth/auth-provider";
import { useChatAttachmentFailureState } from "@/components/copilot/chat-attachment-failure-state";
import { createChatAttachmentsConfig } from "@/components/copilot/chat-multimodal-config";
import { useChatSubmissionQueue } from "@/components/copilot/chat-submission-queue";
import { getCopilotUiCopy } from "@/components/copilot/copilot-ui-copy";
import {
  KeeyaAttachmentChips,
  KeeyaDropOverlay,
  KeeyaFailedAttachmentChips,
  KeeyaUserMessage,
  type CopilotUiCopy,
} from "@/components/copilot/keeya-copilot-composer";
import { useStableComposerInputSlot } from "@/components/copilot/stable-composer-input-slot";
import type {
  WorkspaceAssistantContext,
  WorkspaceAssistantSummary,
} from "@/components/workspace/workspace-shell";
import type { WorkspaceAssistantArtifactContext } from "@/lib/workspace-assistant-context";

type WorkspaceCopilotPanelProps = {
  context: WorkspaceAssistantContext;
  currentArtifact: WorkspaceAssistantArtifactContext | null;
  currentUserDisplayName: string;
  pathname: string;
  summary: WorkspaceAssistantSummary;
  welcomeMessage: string;
};

export function WorkspaceCopilotPanel({
  context,
  currentArtifact,
  currentUserDisplayName,
  pathname,
  summary,
  welcomeMessage,
}: WorkspaceCopilotPanelProps) {
  const { authContext } = useAuth();
  const navigate = useNavigate();
  const locale = useLocale();
  const {
    clearFailedAttachment,
    clearFailureForSuccessfulUpload,
    failedAttachments,
    registerFailedAttachment,
  } = useChatAttachmentFailureState();
  const copy = getCopilotUiCopy(locale);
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

  useAgentContext({
    description:
      "Current Keeya workspace page context. Use backend-backed artifacts for business state, and do not calculate finance results in the browser.",
    value: {
      assistantScope: context.intro,
      availableActions: context.actions,
      // AI 编辑注释：currentArtifact 是详情页主动上报的只读对象摘要。
      // 后端只能把它作为解释和路由上下文，不能把它当成正式分类、对账或审批结果写回。
      currentArtifact,
      page: context.label,
      pathname,
      summary,
      visibleWelcomeMessage: welcomeMessage,
    },
  });

  useFrontendTool(
    {
      description: "Navigate to the Pending queue for human actions.",
      handler: async () => {
        navigate("/app/pending");
        return { route: "/app/pending", status: "opened" };
      },
      name: "openPendingQueue",
    },
    [navigate],
  );

  useFrontendTool(
    {
      description: "Navigate to the report artifacts page.",
      handler: async () => {
        navigate("/app/artifacts/reports");
        return { route: "/app/artifacts/reports", status: "opened" };
      },
      name: "openReports",
    },
    [navigate],
  );

  useFrontendTool(
    {
      description: "Navigate to the invoice artifacts page.",
      handler: async () => {
        navigate("/app/artifacts/invoices");
        return { route: "/app/artifacts/invoices", status: "opened" };
      },
      name: "openInvoices",
    },
    [navigate],
  );

  return (
    <aside className="hidden border-l border-[color:var(--line)] bg-white lg:sticky lg:top-0 lg:block lg:h-screen">
      <div className="flex h-full min-h-0 flex-col px-5 py-4">
        <CopilotChat
          agentId="default"
          attachments={attachmentsConfig}
          chatView={
            ((props: CopilotChatViewProps) => (
              <KeeyaWorkspaceChatView
                copy={copy}
                currentUserDisplayName={currentUserDisplayName}
                failedAttachments={failedAttachments}
                onDismissFailedAttachment={clearFailedAttachment}
                welcomeMessage={welcomeMessage}
                {...props}
              />
            )) as unknown as typeof CopilotChatView
          }
          className="min-h-0 flex-1"
          labels={{
            ...copy.labels,
            welcomeMessageText: welcomeMessage,
          }}
          threadId={`keeya-sidebar-${context.label.toLowerCase()}`}
          welcomeScreen={false}
        />
      </div>
    </aside>
  );
}

type KeeyaWorkspaceChatViewProps = CopilotChatViewProps & {
  copy: CopilotUiCopy;
  currentUserDisplayName: string;
  failedAttachments: Parameters<typeof KeeyaFailedAttachmentChips>[0]["failedAttachments"];
  onDismissFailedAttachment: (attachmentId: string) => void;
  welcomeMessage: string;
};

function KeeyaWorkspaceChatView({
  attachments,
  className,
  copy,
  currentUserDisplayName,
  dragOver,
  failedAttachments,
  onDragLeave,
  onDragOver,
  onDismissFailedAttachment,
  onDrop,
  onRemoveAttachment,
  suggestions: _runtimeSuggestions,
  welcomeMessage,
  ...props
}: KeeyaWorkspaceChatViewProps) {
  const hasAttachments = (attachments?.length ?? 0) > 0;
  const hasUploadingAttachment =
    attachments?.some((attachment) => attachment.status === "uploading") ?? false;
  /**
   *    * 侧边栏聊天也复用同一套串行发送队列，保证主聊天和侧边聊天的用户心智一致。
   * 用户在这里连续输入多条正文时，后续消息会先进入本地队列等待上一轮结束。
   */
  const { queuedSubmissions, removeQueuedSubmission, submitOrQueue } =
    useChatSubmissionQueue({
      isRunning: Boolean(props.isRunning),
      onSubmitMessage: props.onSubmitMessage,
    });

  const messageViewSlot = useMemo<CopilotChatViewProps["messageView"]>(
    () => {
      function UserMessageSlot(userMessageProps: CopilotChatUserMessageProps) {
        return (
          <KeeyaUserMessage
            copy={copy}
            showAvatar={false}
            userDisplayName={currentUserDisplayName}
            {...userMessageProps}
          />
        );
      }

      UserMessageSlot.displayName = "KeeyaWorkspaceUserMessageSlot";

      return {
        assistantMessage: {
          className: "keeya-main-chat-assistant-message",
          markdownRenderer: "keeya-main-chat-assistant-markdown",
          toolbar: "keeya-main-chat-assistant-toolbar",
        },
        className: "keeya-main-chat-message-list",
        userMessage: UserMessageSlot as unknown as typeof CopilotChatUserMessage,
      };
    },
    [copy, currentUserDisplayName],
  );

  const inputSlot = useStableComposerInputSlot(
    {
      copy,
      hasAttachments,
      hasUploadingAttachment,
      /**
       * AI 编辑注释：工作区右侧助手与主聊天共用 CopilotKit 的本地化输入提示。
       * 这里显式保留 placeholder，避免空输入框缺少可输入提示；业务上下文仍由 welcome message 和 agent context 提供。
       */
      hidePlaceholder: false,
      layout: "sidebar",
      onQueueMessage: submitOrQueue,
      onRemoveQueuedSubmission: removeQueuedSubmission,
      queuedSubmissions,
    },
    "KeeyaWorkspaceComposerInputSlot",
  );

  return (
    <CopilotChatView
      {...props}
      attachments={attachments}
      input={inputSlot as unknown as typeof CopilotChatInput}
      messageView={messageViewSlot}
      onRemoveAttachment={onRemoveAttachment}
      welcomeScreen={false}
    >
      {({ input, scrollView }) => (
        <div
          className={["keeya-workspace-chat keeya-main-chat relative flex h-full min-h-0 flex-col", className ?? ""].join(" ")}
          data-copilot-running={props.isRunning ? "true" : "false"}
          data-testid="workspace-copilot-chat"
        >
          <section className="keeya-workspace-welcome keeya-main-chat-rail shrink-0">
            {welcomeMessage}
          </section>

          <section className="keeya-main-chat-scroll keeya-main-chat-rail mt-3 flex min-h-0 flex-1 overflow-hidden">{scrollView}</section>

          <section
            className="keeya-main-chat-composer keeya-main-chat-rail relative z-30 w-full shrink-0"
            onDragLeave={onDragLeave}
            onDragOver={onDragOver}
            onDrop={onDrop}
          >
            {dragOver ? <KeeyaDropOverlay /> : null}

            <div className="keeya-workspace-composer-card overflow-hidden rounded-[8px] border border-[#d6e0ec] bg-white">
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
            </div>
          </section>
        </div>
      )}
    </CopilotChatView>
  );
}
