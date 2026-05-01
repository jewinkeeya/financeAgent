"use client";

import {
  CopilotChatInput,
  CopilotChatUserMessage,
  type CopilotChatInputProps,
  type CopilotChatUserMessageProps,
  type CopilotChatViewProps,
} from "@copilotkit/react-core/v2";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import { CHAT_ATTACHMENTS_CONFIG } from "@/components/copilot/chat-multimodal-config";
import type { FailedChatAttachment } from "@/components/copilot/chat-attachment-failure-state";
import type { QueuedChatSubmission } from "@/components/copilot/chat-submission-queue";
import { ImeAwareComposerTextArea } from "@/components/copilot/composer-ime-guard";
import { getCopilotUiCopy } from "@/components/copilot/copilot-ui-copy";
import { getInitialAvatarDescriptor } from "@/components/workspace/initial-avatar";

export type CopilotUiCopy = ReturnType<typeof getCopilotUiCopy>;
type KeeyaAttachment = NonNullable<CopilotChatViewProps["attachments"]>[number];
type KeeyaAttachmentSource = KeeyaAttachment["source"];
type KeeyaAttachmentDisplayItem = {
  filename?: string;
  id: string;
  size?: number;
  source: KeeyaAttachmentSource;
  status?: KeeyaAttachment["status"];
  thumbnail?: string;
  type: KeeyaAttachment["type"];
};
type CopilotSuggestion = NonNullable<CopilotChatViewProps["suggestions"]>[number];
type FailedChatAttachmentDisplayItem = FailedChatAttachment;

type KeeyaComposerInputProps = CopilotChatInputProps & {
  compact?: boolean;
  copy: CopilotUiCopy;
  hasAttachments?: boolean;
  hasUploadingAttachment?: boolean;
  hidePlaceholder?: boolean;
  layout?: "default" | "sidebar";
  onQueueMessage?: (submitText: string, displayText?: string) => boolean | void;
  onRemoveQueuedSubmission?: (submissionId: string) => void;
  queuedSubmissions?: QueuedChatSubmission[];
};

export function KeeyaComposerInput({
  compact = false,
  copy,
  hasAttachments = false,
  hasUploadingAttachment = false,
  hidePlaceholder = false,
  layout = "default",
  ...props
}: KeeyaComposerInputProps) {
  const value = typeof props.value === "string" ? props.value : "";
  const trimmedValue = value.trim();
  const isProcessing = props.mode === "processing" || Boolean(props.isRunning);
  /**
   *    * 发送区现在要区分三种状态：空闲直发、运行中排队、运行中停止。
   * 只有当前已有下一条纯正文且没有附件待发时，运行中的发送按钮才切换成“加入队列”，
   * 避免用户为了发下一条消息误把上一条回答停掉。
   */
  const canQueue =
    isProcessing &&
    Boolean(props.onQueueMessage) &&
    !hasAttachments &&
    !hasUploadingAttachment &&
    trimmedValue.length > 0;
  const canSend =
    Boolean(props.onSubmitMessage) &&
    !isProcessing &&
    !hasUploadingAttachment &&
    (trimmedValue.length > 0 || hasAttachments);
  const canStop = isProcessing && !canQueue && Boolean(props.onStop);
  const submitActionLabel = canQueue
    ? copy.composer.queueLabel
    : canStop
      ? copy.composer.stopLabel
      : copy.composer.sendLabel;
  const shellClassName = [
    "keeya-composer-shell",
    compact ? "keeya-composer-shell-compact" : "",
    layout === "sidebar" ? "keeya-composer-shell-sidebar" : "",
  ]
    .filter(Boolean)
    .join(" ");

  const handleSubmit = () => {
    if (canQueue) {
      props.onQueueMessage?.(trimmedValue, trimmedValue);
      props.onChange?.("");
      return;
    }

    if (canStop) {
      props.onStop?.();
      return;
    }

    if (!canSend) {
      return;
    }

    props.onSubmitMessage?.(trimmedValue || copy.composer.attachmentOnlyMessage);
  };

  return (
    <CopilotChatInput
      {...props}
      cancelTranscribeButton="keeya-composer-icon-button"
      finishTranscribeButton="keeya-composer-icon-button keeya-composer-icon-button-primary"
      showDisclaimer={false}
    >
      {({
        audioRecorder,
        cancelTranscribeButton,
        containerRef,
        finishTranscribeButton,
        mode,
        onAddFile,
        onStartTranscribe,
        textArea,
      }) => {
        const isTranscribing = mode === "transcribe";
        const isTranscriptionProcessing = mode === "processing";

        const toolControls = (
          <div className="keeya-composer-tools" aria-label="Message tools">
            <ComposerToolButton
              disabled={!onAddFile || isTranscribing}
              label={copy.composer.attachLabel}
              onClick={() => openNativeFilePicker(onAddFile)}
            >
              <AttachIcon />
            </ComposerToolButton>
          </div>
        );
        const messageInput = (
          <div className="keeya-composer-input-area">
            {isTranscribing ? (
              <div className="keeya-composer-recorder">{audioRecorder}</div>
            ) : isTranscriptionProcessing ? (
              <div className="keeya-composer-processing">{copy.composer.transcribingLabel}</div>
            ) : (
              // 这里必须经过 IME 感知包装层，让中文输入法在候选词确认阶段的 Enter
              // 不再触发 CopilotKit 默认发送逻辑；非组合态按键仍然透传给原始 textarea，
              // 这样既能修掉“拼音被提前发出去”的问题，也能把运行中的下一条正文安全加入队列。
              <ImeAwareComposerTextArea
                ariaLabel="Keeya message"
                className="keeya-composer-textarea"
                hidePlaceholder={hidePlaceholder}
                onEnterKeyDown={canQueue ? handleSubmit : undefined}
                textArea={textArea}
              />
            )}
          </div>
        );
        const actionControls = (
          <div className="keeya-composer-actions" aria-label="Message actions">
            {isTranscribing ? (
              <>
                {cancelTranscribeButton}
                {finishTranscribeButton}
              </>
            ) : (
              <>
                <ComposerToolButton
                  disabled={!onStartTranscribe || hasUploadingAttachment}
                  label={copy.composer.voiceLabel}
                  onClick={onStartTranscribe}
                  title={onStartTranscribe ? copy.composer.voiceLabel : copy.composer.voiceUnavailableTitle}
                >
                  <MicIcon />
                </ComposerToolButton>
                <button
                  aria-label={submitActionLabel}
                  className="keeya-composer-send"
                  data-active={canSend || canQueue || canStop ? "true" : "false"}
                  disabled={!canSend && !canQueue && !canStop}
                  onClick={handleSubmit}
                  type="button"
                >
                  {canStop ? <StopIcon /> : <ArrowUpIcon />}
                </button>
              </>
            )}
          </div>
        );

        return (
          <div
            ref={containerRef}
            className={shellClassName}
            data-copilotkit
          >
            {props.queuedSubmissions && props.queuedSubmissions.length > 0 ? (
              <KeeyaQueuedSubmissionList
                copy={copy}
                onRemoveQueuedSubmission={props.onRemoveQueuedSubmission}
                queuedSubmissions={props.queuedSubmissions}
              />
            ) : null}
            <div className="keeya-composer-main">
              {layout === "sidebar" ? (
                <>
                  {messageInput}
                  <div className="keeya-composer-sidebar-actions">
                    {toolControls}
                    {actionControls}
                  </div>
                </>
              ) : (
                <>
                  {toolControls}
                  {messageInput}
                  {actionControls}
                </>
              )}
            </div>
          </div>
        );
      }}
    </CopilotChatInput>
  );
}

/**
 *  * 运行中的后续正文不会立刻发送，而是先进入本地 FIFO 队列。
 * 这里把队列显式展示在输入框顶部，让用户能确认等待顺序，并在真正发出前撤掉某一条。
 */
function KeeyaQueuedSubmissionList({
  copy,
  onRemoveQueuedSubmission,
  queuedSubmissions,
}: {
  copy: CopilotUiCopy;
  onRemoveQueuedSubmission?: (submissionId: string) => void;
  queuedSubmissions: QueuedChatSubmission[];
}) {
  return (
    <div
      aria-label={copy.composer.queuedMessagesLabel}
      className="keeya-composer-queued-list"
      role="list"
    >
      <div className="keeya-composer-queued-header">
        {copy.composer.queuedMessagesLabel}
      </div>

      {queuedSubmissions.map((submission) => (
        <div
          className="keeya-composer-queued-item"
          key={submission.id}
          role="listitem"
        >
          <span className="keeya-composer-queued-status">
            {copy.composer.queuedSubmissionStatusLabel}
          </span>
          <span
            className="keeya-composer-queued-text"
            title={submission.displayText}
          >
            {submission.displayText}
          </span>
          <button
            aria-label={`${copy.composer.removeQueuedSubmissionLabel}: ${submission.displayText}`}
            className="keeya-composer-queued-remove"
            onClick={() => onRemoveQueuedSubmission?.(submission.id)}
            title={copy.composer.removeQueuedSubmissionLabel}
            type="button"
          >
            <CloseIcon />
          </button>
        </div>
      ))}
    </div>
  );
}

type KeeyaUserMessageProps = CopilotChatUserMessageProps & {
  copy: CopilotUiCopy;
  showAvatar?: boolean;
  userDisplayName: string;
};

export function KeeyaUserMessage({
  className,
  copy,
  message,
  showAvatar = true,
  userDisplayName,
  children: _children,
  toolbar,
  ...props
}: KeeyaUserMessageProps) {
  const attachments = useMemo(
    () => getMessageAttachmentItems(message.id, message.content),
    [message.content, message.id],
  );
  const messageText = useMemo(
    () => getUserMessageText(message.content),
    [message.content],
  );
  const visibleMessageText = getVisibleUserMessageText(
    messageText,
    attachments.length,
    copy,
  );
  const userAvatar = useMemo(
    () => (showAvatar ? getInitialAvatarDescriptor(userDisplayName, 36) : null),
    [showAvatar, userDisplayName],
  );

  return (
    <CopilotChatUserMessage
      {...props}
      message={message}
      toolbar={toolbar ?? "keeya-main-chat-user-toolbar"}
    >
      {({ toolbar: renderedToolbar }) => (
        <div
          className={[
            "copilotKitMessage copilotKitUserMessage keeya-main-chat-user-message",
            showAvatar ? "" : "keeya-main-chat-user-message-no-avatar",
            className ?? "",
          ]
            .filter(Boolean)
            .join(" ")}
          data-copilotkit
          data-message-id={message.id}
          data-testid="copilot-user-message"
        >
          <div className="keeya-main-chat-user-content">
            {attachments.length > 0 ? (
              <KeeyaMessageAttachmentList attachments={attachments} copy={copy} />
            ) : null}

            {visibleMessageText ? (
              <div className="keeya-main-chat-user-message-renderer">
                {visibleMessageText}
              </div>
            ) : attachments.length > 0 ? (
              <div className="keeya-main-chat-user-message-renderer keeya-main-chat-user-empty-message">
                {copy.composer.emptyContentLabel}
              </div>
            ) : null}

            {/* AI 编辑注释：CopilotKit 的用户消息 toolbar 内置复制按钮。
                主聊天使用自定义气泡后仍把该 toolbar 固定放在用户正文下方，具体显隐和间距由全局聊天样式统一收口。 */}
            {renderedToolbar}
          </div>

          {userAvatar ? (
            <div
              aria-label={userDisplayName}
              className="keeya-main-chat-user-avatar"
              role="img"
              style={{
                ...userAvatar.style,
                letterSpacing: 0,
              }}
              title={userDisplayName}
            >
              {userAvatar.initial}
            </div>
          ) : null}
        </div>
      )}
    </CopilotChatUserMessage>
  );
}

function KeeyaMessageAttachmentList({
  attachments,
  copy,
}: {
  attachments: KeeyaAttachmentDisplayItem[];
  copy: CopilotUiCopy;
}) {
  const [previewAttachment, setPreviewAttachment] =
    useState<KeeyaAttachmentDisplayItem | null>(null);

  useEffect(() => {
    if (!previewAttachment) {
      return;
    }

    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setPreviewAttachment(null);
      }
    };

    document.addEventListener("keydown", handleEscape);
    return () => document.removeEventListener("keydown", handleEscape);
  }, [previewAttachment]);

  return (
    <>
      <div className="keeya-main-chat-message-attachment-list">
        {attachments.map((attachment) => {
          const attachmentName = getAttachmentName(attachment, copy);
          const previewUrl = getAttachmentPreviewUrl(attachment);

          if (previewUrl) {
            return (
              <button
                aria-label={`${copy.composer.previewAttachmentLabel} ${attachmentName}`}
                className="keeya-main-chat-message-image-preview"
                key={attachment.id}
                onClick={() => setPreviewAttachment(attachment)}
                type="button"
              >
                <img alt={attachmentName} src={previewUrl} />
              </button>
            );
          }

          return (
            <button
              aria-label={`${copy.composer.previewAttachmentLabel} ${attachmentName}`}
              className="keeya-main-chat-message-file-pill"
              key={attachment.id}
              onClick={() => setPreviewAttachment(attachment)}
              type="button"
            >
              <span className="keeya-main-chat-message-file-icon" aria-hidden="true">
                <FileIcon label={getAttachmentDocumentLabel(attachment)} />
              </span>
              <span className="keeya-main-chat-message-file-name">
                {attachmentName}
              </span>
            </button>
          );
        })}
      </div>

      {previewAttachment ? (
        <AttachmentPreviewDialog
          attachment={previewAttachment}
          copy={copy}
          onClose={() => setPreviewAttachment(null)}
        />
      ) : null}
    </>
  );
}

type KeeyaSuggestionListProps = {
  compact?: boolean;
  onSelectSuggestion?: CopilotChatViewProps["onSelectSuggestion"];
  suggestionLoadingIndexes?: CopilotChatViewProps["suggestionLoadingIndexes"];
  suggestions?: CopilotChatViewProps["suggestions"];
};

export function KeeyaSuggestionList({
  compact = false,
  onSelectSuggestion,
  suggestionLoadingIndexes,
  suggestions,
}: KeeyaSuggestionListProps) {
  const loadingSuggestionIndexes = useMemo(
    () => new Set(suggestionLoadingIndexes ?? []),
    [suggestionLoadingIndexes],
  );

  if (!suggestions || suggestions.length === 0) {
    return null;
  }

  return (
    <div className={compact ? "keeya-main-chat-suggestions keeya-main-chat-suggestions-compact" : "keeya-main-chat-suggestions"}>
      {suggestions.map((suggestion, index) => {
        const loading = loadingSuggestionIndexes.has(index) || suggestion.isLoading === true;

        return (
          <button
            aria-busy={loading || undefined}
            className="keeya-main-chat-suggestion"
            disabled={loading}
            key={`${suggestion.title}-${index}`}
            onClick={() => onSelectSuggestion?.(suggestion, index)}
            type="button"
          >
            <SuggestionIcon suggestion={suggestion} />
            {suggestion.title}
          </button>
        );
      })}
    </div>
  );
}

type KeeyaAttachmentChipsProps = {
  attachments?: CopilotChatViewProps["attachments"];
  copy: CopilotUiCopy;
  onRemoveAttachment?: CopilotChatViewProps["onRemoveAttachment"];
};

/**
 * Shows the shared CopilotKit attachment queue as compact composer chips.
 * Dragged files, picker files, and camera captures all arrive through this
 * same list, so preview and removal stay consistent across entry points.
 */
export function KeeyaAttachmentChips({
  attachments,
  copy,
  onRemoveAttachment,
}: KeeyaAttachmentChipsProps) {
  const [previewAttachment, setPreviewAttachment] =
    useState<KeeyaAttachmentDisplayItem | null>(null);

  useEffect(() => {
    if (!previewAttachment) {
      return;
    }

    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setPreviewAttachment(null);
      }
    };

    document.addEventListener("keydown", handleEscape);
    return () => document.removeEventListener("keydown", handleEscape);
  }, [previewAttachment]);

  if (!attachments || attachments.length === 0) {
    return null;
  }

  const handleRemoveAttachment = (attachment: KeeyaAttachment) => {
    setPreviewAttachment((current) =>
      current?.id === attachment.id ? null : current,
    );
    onRemoveAttachment?.(attachment.id);
  };

  return (
    <>
      <div
        className="keeya-main-chat-attachment-chips"
        aria-label={copy.composer.attachedFilesLabel}
      >
        {attachments.map((attachment) => (
          <AttachmentChip
            attachment={attachment}
            copy={copy}
            key={attachment.id}
            onPreview={() => setPreviewAttachment(attachment)}
            onRemove={() => handleRemoveAttachment(attachment)}
          />
        ))}
      </div>

      {previewAttachment ? (
        <AttachmentPreviewDialog
          attachment={previewAttachment}
          copy={copy}
          onClose={() => setPreviewAttachment(null)}
        />
      ) : null}
    </>
  );
}

type KeeyaFailedAttachmentChipsProps = {
  copy: CopilotUiCopy;
  failedAttachments: FailedChatAttachmentDisplayItem[];
  onDismissAttachment?: (attachmentId: string) => void;
};

/**
 * 中文注释：CopilotKit 在 `onUpload` 抛错时会把占位附件直接移出内部队列。
 * 如果我们不额外保留失败态，用户看到的效果就只剩“文件上传了一会儿然后自己消失”。
 * 这里单独渲染失败附件列表，让错误原因在 composer 区域持续可见，直到用户主动关闭
 * 或同一文件重试成功。
 */
export function KeeyaFailedAttachmentChips({
  copy,
  failedAttachments,
  onDismissAttachment,
}: KeeyaFailedAttachmentChipsProps) {
  if (failedAttachments.length === 0) {
    return null;
  }

  return (
    <div
      aria-label={copy.composer.failedUploadsLabel}
      className="keeya-main-chat-failed-attachment-chips"
    >
      {failedAttachments.map((attachment) => (
        <div
          className="keeya-main-chat-failed-attachment-chip"
          key={attachment.id}
        >
          <span
            aria-hidden="true"
            className="keeya-main-chat-failed-attachment-icon"
          >
            <WarningIcon />
          </span>

          <div className="keeya-main-chat-failed-attachment-copy">
            <span className="keeya-main-chat-failed-attachment-name">
              {attachment.fileName}
            </span>
            <span className="keeya-main-chat-failed-attachment-message">
              {attachment.errorMessage || copy.composer.uploadFailedFallbackLabel}
            </span>
          </div>

          <button
            aria-label={`${copy.composer.dismissFailedUploadLabel} ${attachment.fileName}`}
            className="keeya-main-chat-attachment-remove"
            onClick={() => onDismissAttachment?.(attachment.id)}
            type="button"
          >
            <CloseIcon />
          </button>
        </div>
      ))}
    </div>
  );
}

function getMessageAttachmentItems(
  messageId: string,
  content: CopilotChatUserMessageProps["message"]["content"],
) {
  if (!Array.isArray(content)) {
    return [];
  }

  return content
    .map((part, index): KeeyaAttachmentDisplayItem | null => {
      if (!isMessageAttachmentPart(part)) {
        return null;
      }

      const metadata = isRecord(part.metadata) ? part.metadata : undefined;
      const filename = getMetadataString(metadata, "filename");
      const size = getMetadataNumber(metadata, "size");
      const thumbnail = getMetadataString(metadata, "thumbnail");

      return {
        filename,
        id: `${messageId}-${index}-${filename ?? part.type}`,
        size,
        source: part.source,
        thumbnail,
        type: part.type,
      };
    })
    .filter((attachment): attachment is KeeyaAttachmentDisplayItem =>
      Boolean(attachment),
    );
}

function isMessageAttachmentPart(part: unknown): part is {
  metadata?: unknown;
  source: KeeyaAttachmentSource;
  type: KeeyaAttachment["type"];
} {
  if (!isRecord(part) || !isAttachmentSource(part.source)) {
    return false;
  }

  return (
    part.type === "image" ||
    part.type === "audio" ||
    part.type === "video" ||
    part.type === "document"
  );
}

function isAttachmentSource(source: unknown): source is KeeyaAttachmentSource {
  return (
    isRecord(source) &&
    typeof source.type === "string" &&
    typeof source.value === "string"
  );
}

function getUserMessageText(
  content: CopilotChatUserMessageProps["message"]["content"],
) {
  if (!content) {
    return "";
  }

  if (typeof content === "string") {
    return content;
  }

  return content
    .map((part) => {
      if (
        isRecord(part) &&
        part.type === "text" &&
        typeof part.text === "string"
      ) {
        return part.text;
      }

      return "";
    })
    .filter((text) => text.length > 0)
    .join("\n");
}

function getVisibleUserMessageText(
  messageText: string,
  attachmentCount: number,
  copy: CopilotUiCopy,
) {
  const trimmedMessageText = messageText.trim();

  if (
    attachmentCount > 0 &&
    trimmedMessageText === copy.composer.attachmentOnlyMessage
  ) {
    return "";
  }

  return trimmedMessageText;
}

function getMetadataString(
  metadata: Record<string, unknown> | undefined,
  key: string,
) {
  const value = metadata?.[key];
  return typeof value === "string" ? value : undefined;
}

function getMetadataNumber(
  metadata: Record<string, unknown> | undefined,
  key: string,
) {
  const value = metadata?.[key];
  return typeof value === "number" ? value : undefined;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object";
}

function AttachmentChip({
  attachment,
  copy,
  onPreview,
  onRemove,
}: {
  attachment: KeeyaAttachment;
  copy: CopilotUiCopy;
  onPreview: () => void;
  onRemove: () => void;
}) {
  const attachmentName = getAttachmentName(attachment, copy);
  const attachmentSize = formatAttachmentSize(attachment.size);

  return (
    <div
      className="keeya-main-chat-attachment-chip"
      data-uploading={attachment.status === "uploading" ? "true" : "false"}
    >
      <button
        aria-label={`${copy.composer.previewAttachmentLabel} ${attachmentName}`}
        className="keeya-main-chat-attachment-preview-trigger"
        disabled={attachment.status === "uploading"}
        onClick={onPreview}
        type="button"
      >
        <AttachmentChipVisual attachment={attachment} />
        <span className="keeya-main-chat-attachment-copy">
          <span className="keeya-main-chat-attachment-name">{attachmentName}</span>
          {attachmentSize ? (
            <span className="keeya-main-chat-attachment-size">{attachmentSize}</span>
          ) : null}
        </span>
      </button>

      <button
        aria-label={`${copy.composer.removeAttachmentLabel} ${attachmentName}`}
        className="keeya-main-chat-attachment-remove"
        onClick={onRemove}
        type="button"
      >
        <CloseIcon />
      </button>
    </div>
  );
}

function AttachmentChipVisual({
  attachment,
}: {
  attachment: KeeyaAttachmentDisplayItem;
}) {
  const previewUrl = getAttachmentPreviewUrl(attachment);

  if (previewUrl) {
    return (
      <img
        alt=""
        className="keeya-main-chat-attachment-thumb"
        src={previewUrl}
      />
    );
  }

  return (
    <span className="keeya-main-chat-attachment-file-icon" aria-hidden="true">
      {attachment.status === "uploading" ? (
        <LoadingIcon />
      ) : (
        <FileIcon label={getAttachmentDocumentLabel(attachment)} />
      )}
    </span>
  );
}

function AttachmentPreviewDialog({
  attachment,
  copy,
  onClose,
}: {
  attachment: KeeyaAttachmentDisplayItem;
  copy: CopilotUiCopy;
  onClose: () => void;
}) {
  const attachmentName = getAttachmentName(attachment, copy);
  const attachmentSize = formatAttachmentSize(attachment.size);

  return (
    <div
      aria-label={`${copy.composer.previewAttachmentLabel} ${attachmentName}`}
      aria-modal="true"
      className="keeya-main-chat-attachment-preview-backdrop"
      onClick={onClose}
      role="dialog"
    >
      <div
        className="keeya-main-chat-attachment-preview-panel"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="keeya-main-chat-attachment-preview-header">
          <div className="keeya-main-chat-attachment-preview-title">
            <span>{attachmentName}</span>
            {attachmentSize ? <small>{attachmentSize}</small> : null}
          </div>
          <button
            aria-label={copy.composer.closePreviewLabel}
            className="keeya-main-chat-attachment-preview-close"
            onClick={onClose}
            type="button"
          >
            <CloseIcon />
          </button>
        </div>

        <div className="keeya-main-chat-attachment-preview-body">
          <AttachmentPreviewContent attachment={attachment} copy={copy} />
        </div>
      </div>
    </div>
  );
}

function AttachmentPreviewContent({
  attachment,
  copy,
}: {
  attachment: KeeyaAttachmentDisplayItem;
  copy: CopilotUiCopy;
}) {
  const attachmentName = getAttachmentName(attachment, copy);
  const sourceUrl = getAttachmentSourceUrl(attachment);
  const mimeType = getAttachmentMimeType(attachment);

  if (!sourceUrl) {
    return (
      <div className="keeya-main-chat-attachment-preview-empty">
        <LoadingIcon />
        <span>{copy.composer.preparingPreviewLabel}</span>
      </div>
    );
  }

  if (attachment.type === "image") {
    return <img alt={attachmentName} src={sourceUrl} />;
  }

  if (attachment.type === "video") {
    return <video controls src={sourceUrl} />;
  }

  if (attachment.type === "audio") {
    return <audio controls src={sourceUrl} />;
  }

  if (mimeType.includes("pdf") || mimeType.startsWith("text/")) {
    return <iframe src={sourceUrl} title={attachmentName} />;
  }

  return (
    <div className="keeya-main-chat-attachment-preview-empty">
      <FileIcon label={getAttachmentDocumentLabel(attachment)} />
      <span>{attachmentName}</span>
      <a href={sourceUrl} rel="noreferrer" target="_blank">
        {copy.composer.openFileLabel}
      </a>
    </div>
  );
}

function getAttachmentPreviewUrl(attachment: KeeyaAttachmentDisplayItem) {
  if (attachment.thumbnail) {
    return attachment.thumbnail;
  }

  if (attachment.status === "uploading" || attachment.type !== "image") {
    return null;
  }

  const mimeType = getAttachmentMimeType(attachment);
  if (mimeType === "image/heic" || mimeType === "image/heif") {
    return null;
  }

  return getAttachmentSourceUrl(attachment);
}

function getAttachmentSourceUrl(attachment: KeeyaAttachmentDisplayItem) {
  if (!attachment.source.value) {
    return null;
  }

  if (attachment.source.type === "url") {
    return attachment.source.value;
  }

  return `data:${attachment.source.mimeType};base64,${attachment.source.value}`;
}

function getAttachmentMimeType(attachment: KeeyaAttachmentDisplayItem) {
  return attachment.source.mimeType ?? "";
}

function getAttachmentName(
  attachment: KeeyaAttachmentDisplayItem,
  copy: CopilotUiCopy,
) {
  return (
    attachment.filename ||
    `${copy.composer.attachmentFallbackLabel} ${attachment.type}`
  );
}

function getAttachmentDocumentLabel(attachment: KeeyaAttachmentDisplayItem) {
  const mimeType = getAttachmentMimeType(attachment);

  if (mimeType.includes("pdf")) {
    return "PDF";
  }

  if (mimeType.includes("sheet") || mimeType.includes("excel")) {
    return "XLS";
  }

  if (mimeType.includes("word") || mimeType.includes("document")) {
    return "DOC";
  }

  if (mimeType.startsWith("text/")) {
    return "TXT";
  }

  if (attachment.type === "audio") {
    return "AUD";
  }

  if (attachment.type === "video") {
    return "VID";
  }

  return "FILE";
}

function WarningIcon() {
  return (
    <svg
      aria-hidden="true"
      fill="none"
      viewBox="0 0 20 20"
      xmlns="http://www.w3.org/2000/svg"
    >
      <path
        d="M10 3.25 17 16.5H3L10 3.25Z"
        fill="currentColor"
        opacity="0.18"
      />
      <path
        d="M10 6.25v4.75M10 14h.01M10 3.25 17 16.5H3L10 3.25Z"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="1.5"
      />
    </svg>
  );
}

function formatAttachmentSize(size: number | undefined) {
  if (!size) {
    return null;
  }

  if (size < 1024) {
    return `${size} B`;
  }

  if (size < 1024 * 1024) {
    return `${(size / 1024).toFixed(1)} KB`;
  }

  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

export function KeeyaDropOverlay() {
  const copy = getCopilotUiCopy();

  return (
    <div className="pointer-events-none absolute inset-0 z-40 grid place-items-center rounded-[8px] border-2 border-dashed border-[#30b6a7] bg-[#f1fffb]/90 text-sm font-extrabold text-[#0d6f67] backdrop-blur-sm">
      {copy.composer.dropLabel}
    </div>
  );
}

function ComposerToolButton({
  children,
  disabled,
  label,
  onClick,
  title,
}: {
  children: ReactNode;
  disabled?: boolean;
  label: string;
  onClick?: () => void;
  title?: string;
}) {
  return (
    <button
      className="keeya-composer-tool-button"
      disabled={disabled}
      onClick={onClick}
      title={title ?? label}
      type="button"
    >
      {children}
      <span className="sr-only">{label}</span>
    </button>
  );
}

function openNativeFilePicker(onAddFile: (() => void) | undefined) {
  if (!onAddFile) {
    return;
  }

  const input =
    typeof document === "undefined"
      ? null
      : document.querySelector<HTMLInputElement>('input[type="file"][accept]');

  if (input) {
    // AI 编辑注释：浏览器不会为同一个 file input 的同名文件选择重复触发
    // change；用户把附件 chip 关闭后，CopilotKit 的隐藏 input 仍可能保留上一次
    // value。打开系统选择器前先清空 value，确保同名凭证可以被再次选择和上传。
    input.value = "";
    input.accept = CHAT_ATTACHMENTS_CONFIG.accept ?? "*/*";
    input.removeAttribute("capture");
  }

  onAddFile();
}

function SuggestionIcon({ suggestion }: { suggestion: CopilotSuggestion }) {
  const normalized = suggestion.title.toLowerCase();

  if (normalized.includes("analysis") || normalized.includes("explain")) {
    return <AnalysisIcon />;
  }

  return <ReportIcon />;
}

function AttachIcon() {
  return (
    <svg aria-hidden="true" fill="none" viewBox="0 0 24 24">
      <path
        d="M8 12.5 13.9 6.6a3.2 3.2 0 0 1 4.5 4.5l-7.2 7.2a4.8 4.8 0 0 1-6.8-6.8l7.7-7.7"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="2"
      />
    </svg>
  );
}

function MicIcon() {
  return (
    <svg aria-hidden="true" fill="none" viewBox="0 0 24 24">
      <path
        d="M12 4a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V7a3 3 0 0 0-3-3Z"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="2"
      />
      <path
        d="M5 11.5a7 7 0 0 0 14 0M12 18.5V21"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="2"
      />
    </svg>
  );
}

function ArrowUpIcon() {
  return (
    <svg aria-hidden="true" fill="none" viewBox="0 0 24 24">
      <path
        d="M12 19V5M6.5 10.5 12 5l5.5 5.5"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="2.3"
      />
    </svg>
  );
}

function StopIcon() {
  return (
    <svg aria-hidden="true" fill="currentColor" viewBox="0 0 24 24">
      <rect height="10" rx="1.8" width="10" x="7" y="7" />
    </svg>
  );
}

function ReportIcon() {
  return (
    <svg aria-hidden="true" fill="none" viewBox="0 0 24 24">
      <path
        d="M7 3h7l4 4v14H7V3Z"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="2"
      />
      <path
        d="M14 3v5h5M10 13h5M10 17h4"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="2"
      />
    </svg>
  );
}

function AnalysisIcon() {
  return (
    <svg aria-hidden="true" fill="none" viewBox="0 0 24 24">
      <path
        d="M12 3v3M12 18v3M4.2 7.5l2.6 1.5M17.2 15l2.6 1.5M4.2 16.5 6.8 15M17.2 9l2.6-1.5"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="2"
      />
      <circle cx="12" cy="12" r="4" stroke="currentColor" strokeWidth="2" />
    </svg>
  );
}

function FileIcon({ label }: { label: string }) {
  return (
    <span className="keeya-main-chat-attachment-file-label" aria-hidden="true">
      {label}
    </span>
  );
}

function LoadingIcon() {
  return (
    <svg aria-hidden="true" fill="none" viewBox="0 0 24 24">
      <circle
        cx="12"
        cy="12"
        r="8"
        stroke="currentColor"
        strokeOpacity="0.25"
        strokeWidth="3"
      />
      <path
        d="M20 12a8 8 0 0 0-8-8"
        stroke="currentColor"
        strokeLinecap="round"
        strokeWidth="3"
      />
    </svg>
  );
}

function CloseIcon() {
  return (
    <svg aria-hidden="true" fill="none" viewBox="0 0 24 24">
      <path
        d="m7 7 10 10M17 7 7 17"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="2.2"
      />
    </svg>
  );
}
