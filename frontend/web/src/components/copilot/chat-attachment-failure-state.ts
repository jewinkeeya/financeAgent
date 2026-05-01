"use client";

import { useCallback, useState } from "react";

import type {
  ChatAttachmentUploadFailedEvent,
  ChatAttachmentUploadSucceededEvent,
} from "@/components/copilot/chat-multimodal-config";

export type FailedChatAttachment = {
  errorMessage: string;
  fileName: string;
  fileSize: number;
  id: string;
  mimeType: string;
};

type ChatAttachmentFileLike = {
  name: string;
  size: number;
  type?: string;
};

/**
 * 中文注释：失败附件不应该用随机 id。
 * 同一个文件如果重复重试，我们希望新的失败信息覆盖旧提示；如果后续重传成功，
 * 也要能按同一把 key 把残留失败态清掉。因此这里统一使用文件名 + 大小 + MIME
 * 作为前端去重键。
 */
export function buildFailedChatAttachmentId(file: ChatAttachmentFileLike) {
  return [file.name, String(file.size), file.type ?? ""].join("::");
}

/**
 * 中文注释：把 CopilotKit `onUploadFailed` 事件收敛成我们自己的渲染对象。
 * 这里不保留原始 File 引用，避免把大文件 Blob 长时间挂在 React state 里；
 * UI 真正需要的只有文件名、大小、MIME 和可读错误消息。
 */
export function buildFailedChatAttachment(
  event: ChatAttachmentUploadFailedEvent,
): FailedChatAttachment {
  return {
    errorMessage: normalizeFailedChatAttachmentMessage(event.message),
    fileName: event.file.name,
    fileSize: event.file.size,
    id: buildFailedChatAttachmentId(event.file),
    mimeType: event.file.type ?? "",
  };
}

/**
 * 中文注释：失败态列表按“同一文件覆盖”策略更新。
 * 这样重复尝试同一附件时，用户看到的永远是最新一次失败原因，而不是堆积多条重复提示。
 */
export function upsertFailedChatAttachment(
  current: FailedChatAttachment[],
  event: ChatAttachmentUploadFailedEvent,
) {
  const nextItem = buildFailedChatAttachment(event);

  return [
    ...current.filter((item) => item.id !== nextItem.id),
    nextItem,
  ];
}

/**
 * 中文注释：成功上传同一文件后，应立即清掉历史失败态。
 * 否则用户重试成功后，聊天框里还挂着旧红色错误条，会误导成“这次依然失败”。
 */
export function clearFailedChatAttachmentForFile(
  current: FailedChatAttachment[],
  file: ChatAttachmentFileLike,
) {
  const targetId = buildFailedChatAttachmentId(file);
  return current.filter((item) => item.id !== targetId);
}

export function useChatAttachmentFailureState() {
  const [failedAttachments, setFailedAttachments] = useState<FailedChatAttachment[]>([]);

  const registerFailedAttachment = useCallback(
    (event: ChatAttachmentUploadFailedEvent) => {
      setFailedAttachments((current) => upsertFailedChatAttachment(current, event));
    },
    [],
  );

  const clearFailedAttachment = useCallback((attachmentId: string) => {
    setFailedAttachments((current) =>
      current.filter((item) => item.id !== attachmentId),
    );
  }, []);

  const clearFailureForSuccessfulUpload = useCallback(
    (event: ChatAttachmentUploadSucceededEvent) => {
      setFailedAttachments((current) =>
        clearFailedChatAttachmentForFile(current, event.file),
      );
    },
    [],
  );

  return {
    clearFailedAttachment,
    clearFailureForSuccessfulUpload,
    failedAttachments,
    registerFailedAttachment,
  };
}

function normalizeFailedChatAttachmentMessage(message: string | undefined) {
  const trimmedMessage = message?.trim();

  if (trimmedMessage) {
    return trimmedMessage;
  }

  return "Attachment upload failed.";
}
