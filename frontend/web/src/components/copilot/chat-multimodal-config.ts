import type { AttachmentsConfig } from "@copilotkit/react-core/v2";
import type { AuthSessionContext } from "@keeya/contracts";

import {
  uploadSourceFile,
  type SourceFileUploadResponse,
} from "@/lib/upload-task-api";

export const CHAT_ATTACHMENT_MAX_SIZE_BYTES = 10 * 1024 * 1024;

export const CHAT_ATTACHMENT_ACCEPT = [
  "image/*",
  "application/pdf",
  "text/csv",
  "application/csv",
  "application/ofx",
  "application/x-ofx",
  "application/vnd.ms-excel",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  "text/ofx",
  ".csv",
  ".heic",
  ".heif",
  ".jpeg",
  ".jpg",
  ".ofx",
  ".pdf",
  ".png",
  ".xls",
  ".xlsx",
].join(",");

const CHAT_ATTACHMENT_SUPPORTED_EXTENSIONS = new Set([
  ".csv",
  ".heic",
  ".heif",
  ".jpeg",
  ".jpg",
  ".ofx",
  ".pdf",
  ".png",
  ".xls",
  ".xlsx",
]);

const CHAT_ATTACHMENT_SUPPORTED_MIME_TYPES = new Set([
  "application/csv",
  "application/ofx",
  "application/pdf",
  "application/x-ofx",
  "application/vnd.ms-excel",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  "image/heic",
  "image/heif",
  "image/jpeg",
  "image/jpg",
  "image/png",
  "text/csv",
  "text/ofx",
]);

const CHAT_ATTACHMENT_UNSUPPORTED_MESSAGE =
  "Main Chat only accepts PDF, CSV/OFX, XLS/XLSX, or PNG/JPEG/HEIC finance files.";

export type ChatAttachmentUploadFailedEvent = Parameters<
  NonNullable<AttachmentsConfig["onUploadFailed"]>
>[0];

export type ChatAttachmentUploadSucceededEvent = {
  file: File;
  sourceFile: SourceFileUploadResponse;
};

type CreateChatAttachmentsConfigInput = {
  authContext?: AuthSessionContext | null;
  onUploadFailed?: (event: ChatAttachmentUploadFailedEvent) => void;
  onUploadSucceeded?: (event: ChatAttachmentUploadSucceededEvent) => void;
  unsupportedMessage?: string;
};

export function createChatAttachmentsConfig({
  authContext = null,
  onUploadFailed,
  onUploadSucceeded,
  unsupportedMessage = CHAT_ATTACHMENT_UNSUPPORTED_MESSAGE,
}: CreateChatAttachmentsConfigInput = {}): AttachmentsConfig {
  return {
    accept: CHAT_ATTACHMENT_ACCEPT,
    enabled: true,
    maxSize: CHAT_ATTACHMENT_MAX_SIZE_BYTES,
    onUploadFailed,
    onUpload: authContext
      ? async (file) => {
          assertChatAttachmentSupported(file, unsupportedMessage);

          // CopilotKit 默认只会把附件转成聊天 content part。
          // 主聊天里的财务文件必须先走正式 SourceFile 上传入口，让后端生成
          // source_file_id 并执行 auto_dispatch；随后只把引用和任务 metadata
          // 放进聊天消息，禁止把浏览器本地文件内容当作 OCR 业务输入。
          const sourceFile = await uploadSourceFile({
            authContext,
            file,
          });
          onUploadSucceeded?.({
            file,
            sourceFile,
          });
          return {
            metadata: buildSourceFileAttachmentMetadata(sourceFile, file),
            mimeType: sourceFile.mime_type,
            // 中文注释：Main Chat 预览如果继续直接指向受鉴权保护的
            // `/source-files/{id}/download`，CopilotKit 自己发起的预览请求不会带
            // `X-Keeya-Session-Id`，浏览器会立刻收到 401。这里改成只把“预览载体”
            // 换成本地 data URL；真正 OCR/派单/审计真相仍以后端刚返回的
            // `source_file_id` 为准，不把浏览器附件内容重新当作业务输入。
            type: "data",
            // 中文注释：CopilotKit 聊天渲染层在读取 `source.type === "data"` 的附件时，
            // 会自己把 `value` 重新组装成 `data:${mimeType};base64,...`。
            // 这里如果提前返回完整 data URL，图片/文件预览就会被重复包一层前缀，
            // 浏览器最终拿到非法 `src`，拖拽进 Main Chat 的图片不会显示缩略图。
            // 因此上传配置只返回纯 base64 载荷，把最终 URL 拼接职责留给统一渲染层。
            value: await buildLocalPreviewBase64(file),
          };
        }
      : undefined,
  };
}

export const CHAT_ATTACHMENTS_CONFIG = createChatAttachmentsConfig();

function buildSourceFileAttachmentMetadata(sourceFile: SourceFileUploadResponse, file: File) {
  return {
    ...(sourceFile.auto_dispatch_skipped
      ? { auto_dispatch_skipped: sourceFile.auto_dispatch_skipped }
      : {}),
    ...(sourceFile.auto_dispatched_job
      ? { auto_dispatched_job: sourceFile.auto_dispatched_job }
      : {}),
    // AI 编辑注释：source_files.original_filename 是正式展示名；这里继续携带
    // filename 只作为老记录或异常降级时的 Main Chat 展示兜底，不参与审批事实判断。
    filename: sourceFile.original_filename || file.name,
    mime_type: sourceFile.mime_type || file.type || "",
    source_file_id: sourceFile.source_file_id,
  };
}

async function buildLocalPreviewBase64(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  const chunkSize = 0x8000;

  // 中文注释：10MB 上限下如果一次性把整段 Uint8Array 展开到
  // `String.fromCharCode(...bytes)`，浏览器和测试运行时都可能因为参数过长直接抛错。
  // 分块拼接可以兼顾 Main Chat 本地预览稳定性，同时不引入 Node-only Buffer 依赖。
  for (let index = 0; index < bytes.length; index += chunkSize) {
    const chunk = bytes.subarray(index, index + chunkSize);
    binary += String.fromCharCode(...chunk);
  }

  return btoa(binary);
}

function assertChatAttachmentSupported(file: File, unsupportedMessage: string) {
  const fileName = file.name.trim().toLowerCase();
  const extension =
    fileName.lastIndexOf(".") >= 0 ? fileName.slice(fileName.lastIndexOf(".")) : "";
  const mimeType = file.type.split(";", 1)[0].trim().toLowerCase();

  /**
   * 中文注释：Main Chat 的附件最终都要落到 `/source-files`。
   * 后端当前只接受 PDF、CSV/OFX 和几种票据图片；如果前端继续放任 xlsx、txt、
   * webp 之类文件进入上传链路，用户会先看到“上传中”，随后再被后端拒绝并从
   * CopilotKit 队列里移除，体感就是“附件自己消失了”。这里先按后端真实口径做前置校验。
   */
  if (
    !CHAT_ATTACHMENT_SUPPORTED_EXTENSIONS.has(extension) &&
    !CHAT_ATTACHMENT_SUPPORTED_MIME_TYPES.has(mimeType)
  ) {
    throw new Error(unsupportedMessage);
  }
}
