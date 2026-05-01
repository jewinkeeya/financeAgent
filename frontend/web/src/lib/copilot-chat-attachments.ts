type PendingChatAttachment = {
  expiresAtMs: number;
  sourceFileId: string;
};

const DEFAULT_ATTACHMENT_TTL_SEC = 300;
const pendingAttachments: PendingChatAttachment[] = [];

export function pushAttachment(
  sourceFileId: string,
  expiresInSec = DEFAULT_ATTACHMENT_TTL_SEC,
  nowMs = Date.now(),
) {
  const normalizedSourceFileId = sourceFileId.trim();
  if (!normalizedSourceFileId || expiresInSec <= 0) {
    return;
  }

  const existingIndex = pendingAttachments.findIndex(
    (attachment) => attachment.sourceFileId === normalizedSourceFileId,
  );
  if (existingIndex >= 0) {
    pendingAttachments.splice(existingIndex, 1);
  }

  // 这里保存的是下一轮聊天请求的 SourceFile 引用，不保存文件内容或
  // OCR 结果；业务可信边界仍由后端按 source_files/jobs 表重新校验。
  pendingAttachments.push({
    expiresAtMs: nowMs + expiresInSec * 1000,
    sourceFileId: normalizedSourceFileId,
  });
}

export function consumeAttachments(nowMs = Date.now()): string[] {
  const activeAttachments = pendingAttachments.filter(
    (attachment) => attachment.expiresAtMs > nowMs,
  );
  pendingAttachments.splice(0, pendingAttachments.length);
  pendingAttachments.push(...activeAttachments);

  const sourceFileIds = activeAttachments.map((attachment) => attachment.sourceFileId);
  pendingAttachments.splice(0, pendingAttachments.length);
  return sourceFileIds;
}

export function buildCopilotChatAttachmentProperties(baseProperties: Record<string, unknown>) {
  const metadata: Record<string, unknown> = {};

  Object.defineProperty(metadata, "attachments", {
    enumerable: true,
    get() {
      const sourceFileIds = consumeAttachments();
      if (sourceFileIds.length === 0) {
        return undefined;
      }
      return { source_file_ids: sourceFileIds };
    },
  });

  // CopilotKit 当前只暴露 provider-level properties；通过可枚举 getter
  // 把消费动作延迟到请求序列化时，避免 React render 阶段提前清空上传引用。
  return {
    ...baseProperties,
    metadata,
  };
}
