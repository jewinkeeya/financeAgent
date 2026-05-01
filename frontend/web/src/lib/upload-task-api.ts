import type {
  AuthSessionContext,
  RequiredActionType,
  SourceChannel,
  TaskState,
  VerificationStatus,
} from "@keeya/contracts";

import { ApiError, buildApiUrl, readStoredSessionId, requestJson } from "@/lib/api-client";
import { pushAttachment } from "@/lib/copilot-chat-attachments";

export const DESKTOP_SOURCE_FILE_LIMIT_BYTES = 50 * 1024 * 1024;

export type UploadTaskKind = "bank_statement" | "voucher";

export type UploadFileValidationResult =
  | {
      ok: true;
    }
  | {
      ok: false;
      reason: "file_too_large" | "unsupported_format";
    };

export type UploadFileLike = {
  name: string;
  size: number;
  type?: string;
};

export type SourceFileUploadResponse = {
  auto_dispatch_skipped?: {
    reason_code: string;
  } | null;
  auto_dispatched_job?: {
    job_id: string;
    job_type: string;
    task_state: TaskState;
  } | null;
  checksum: string;
  company_id: string;
  created_at: string;
  download_url: string;
  file_size: number;
  idempotent_reused: boolean;
  mime_type: string;
  original_filename?: string | null;
  source_channel: SourceChannel;
  source_file_id: string;
  storage_key: string;
};

export type UploadTaskResponse = {
  accepted?: boolean;
  action_expires_at?: string | null;
  action_token?: string | null;
  business_ref_id: string;
  business_ref_type: string;
  context_summary?: unknown;
  job_id: string;
  job_type: string;
  job_version?: number;
  message?: string;
  message_version?: number;
  object_version?: string | null;
  required_action_type?: RequiredActionType | null;
  status?: string;
  task_state: TaskState;
  verification_status: VerificationStatus;
};

export type SubmitTaskInput = {
  authContext: AuthSessionContext;
  locale: string;
  sourceFileId: string;
};

export type SubmitBankStatementTaskInput = SubmitTaskInput & {
  bankAccountId?: string | null;
};

export type PollTaskSummaryInput = {
  authContext: AuthSessionContext;
  getDelayMs?: (attempt: number) => number;
  jobId: string;
  signal?: AbortSignal;
  taskKind: UploadTaskKind;
};

const BANK_STATEMENT_EXTENSIONS = new Set([".csv", ".ofx", ".pdf"]);
const BANK_STATEMENT_MIME_TYPES = new Set([
  "application/csv",
  "application/ofx",
  "application/pdf",
  "application/x-ofx",
  "text/csv",
  "text/ofx",
]);
const VOUCHER_EXTENSIONS = new Set([
  ".heic",
  ".heif",
  ".jpeg",
  ".jpg",
  ".pdf",
  ".png",
  ".xls",
  ".xlsx",
]);
const VOUCHER_MIME_TYPES = new Set([
  "application/pdf",
  "application/vnd.ms-excel",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  "image/heic",
  "image/heif",
  "image/jpeg",
  "image/jpg",
  "image/png",
]);
const ACTIONABLE_OR_TERMINAL_TASK_STATES = new Set<TaskState>([
  "cancelled",
  "expired",
  "failed",
  "requires_user_action",
  "succeeded",
]);

export function validateUploadFile(
  file: UploadFileLike,
  kind: UploadTaskKind,
): UploadFileValidationResult {
  if (file.size > DESKTOP_SOURCE_FILE_LIMIT_BYTES) {
    return { ok: false, reason: "file_too_large" };
  }

  const extension = getFileExtension(file.name);
  const mimeType = (file.type ?? "").split(";", 1)[0].trim().toLowerCase();
  const allowedExtensions = kind === "bank_statement" ? BANK_STATEMENT_EXTENSIONS : VOUCHER_EXTENSIONS;
  const allowedMimeTypes = kind === "bank_statement" ? BANK_STATEMENT_MIME_TYPES : VOUCHER_MIME_TYPES;

  if (!allowedExtensions.has(extension) && !allowedMimeTypes.has(mimeType)) {
    return { ok: false, reason: "unsupported_format" };
  }

  return { ok: true };
}

export async function uploadSourceFile({
  authContext,
  file,
  signal,
}: {
  authContext: AuthSessionContext;
  file: File;
  signal?: AbortSignal;
}): Promise<SourceFileUploadResponse> {
  const query = buildAuthMirrorQuery(authContext);
  query.set("source_channel", "desktop");
  const headers = buildAuthMirrorHeaders(authContext);
  headers.set("Content-Type", file.type || "application/octet-stream");
  headers.set("X-Keeya-Source-Filename", encodeSourceFilenameHeader(file.name));
  applySessionHeader(headers);

  const response = await fetch(buildApiUrl(`/source-files?${query.toString()}`), {
    body: file,
    credentials: "include",
    headers,
    method: "POST",
    signal,
  });

  if (!response.ok) {
    throw new ApiError(await getResponseErrorMessage(response), response.status);
  }

  const sourceFile = (await response.json()) as SourceFileUploadResponse;
  // 上传成功后只把 SourceFile 引用放进下一轮聊天 metadata，
  // 不把本地文件内容或自动派单结果复制到聊天状态里。
  pushAttachment(sourceFile.source_file_id);
  return sourceFile;
}

export async function submitInvoiceOcrTask({
  authContext,
  locale,
  sourceFileId,
}: SubmitTaskInput): Promise<UploadTaskResponse> {
  return requestJson<UploadTaskResponse>("/ocr/parse-invoice", {
    body: {
      ...buildTaskAuthBody(authContext, locale),
      source_channel: "desktop",
      source_file_id: sourceFileId,
    },
    headers: buildAuthMirrorHeaders(authContext),
    method: "POST",
  });
}

export async function submitBankStatementParseTask({
  authContext,
  bankAccountId,
  locale,
  sourceFileId,
}: SubmitBankStatementTaskInput): Promise<UploadTaskResponse> {
  const body: Record<string, unknown> = {
    ...buildTaskAuthBody(authContext, locale),
    source_channel: "desktop",
    source_file_id: sourceFileId,
  };
  if (bankAccountId) {
    body.bank_account_id = bankAccountId;
  }

  // 银行流水的 `file_text/file_name/mime_type` 必须由后端从
  // SourceFile 派生。前端只提交 SourceFile 引用和身份镜像，避免浏览器把
  // 本地文本、缓存或伪造 payload 写成可恢复的业务输入快照。
  return requestJson<UploadTaskResponse>("/bank-statements/parse", {
    body,
    headers: buildAuthMirrorHeaders(authContext),
    method: "POST",
  });
}

export async function fetchTaskSummary({
  authContext,
  jobId,
  signal,
  taskKind,
}: {
  authContext: AuthSessionContext;
  jobId: string;
  signal?: AbortSignal;
  taskKind: UploadTaskKind;
}): Promise<UploadTaskResponse> {
  const basePath = taskKind === "bank_statement" ? "/bank-statements/tasks" : "/ocr/tasks";
  const query = new URLSearchParams({
    company_id: authContext.company.id,
  });
  return requestJson<UploadTaskResponse>(`${basePath}/${encodeURIComponent(jobId)}?${query.toString()}`, {
    headers: buildAuthMirrorHeaders(authContext),
    method: "GET",
    signal,
  });
}

export async function pollTaskSummary({
  authContext,
  getDelayMs = (attempt) => (attempt < 5 ? 1_000 : 2_500),
  jobId,
  signal,
  taskKind,
}: PollTaskSummaryInput): Promise<UploadTaskResponse> {
  let attempt = 0;

  while (true) {
    throwIfAborted(signal);
    const summary = await fetchTaskSummary({ authContext, jobId, signal, taskKind });
    if (ACTIONABLE_OR_TERMINAL_TASK_STATES.has(summary.task_state)) {
      return summary;
    }
    await delay(getDelayMs(attempt), signal);
    attempt += 1;
  }
}

export function isActionableOrTerminalTaskState(taskState: TaskState) {
  return ACTIONABLE_OR_TERMINAL_TASK_STATES.has(taskState);
}

function buildTaskAuthBody(authContext: AuthSessionContext, locale: string) {
  const mirror = readAuthMirror(authContext);
  return {
    actor_id: mirror.actorId,
    channel: mirror.channel,
    company_id: mirror.companyId,
    locale,
    role: mirror.role,
  };
}

function buildAuthMirrorQuery(authContext: AuthSessionContext) {
  const mirror = readAuthMirror(authContext);
  return new URLSearchParams({
    actor_id: mirror.actorId,
    channel: mirror.channel,
    company_id: mirror.companyId,
    role: mirror.role,
  });
}

function buildAuthMirrorHeaders(authContext: AuthSessionContext) {
  // 鉴权已经统一只依赖真实 session；这里保留空 Headers 容器，
  // 供后续叠加 `X-Keeya-Session-Id` 与业务请求头，不再继续发送 local 调试镜像头。
  void authContext;
  return new Headers();
}

function readAuthMirror(authContext: AuthSessionContext) {
  // 所有请求镜像字段都从同一份结构化 auth context 投影，避免 body、
  // query 和 header 分别读取不同层级字段后出现 company/actor/role 不一致。
  return {
    actorId: authContext.actor.id,
    channel: authContext.session.channel,
    companyId: authContext.company.id,
    role: authContext.actor.role,
    userId: authContext.user.id ?? authContext.actor.id,
  };
}

function applySessionHeader(headers: Headers) {
  const sessionId = readStoredSessionId();
  if (sessionId && !headers.has("X-Keeya-Session-Id")) {
    headers.set("X-Keeya-Session-Id", sessionId);
  }
}

function encodeSourceFilenameHeader(filename: string) {
  // Fetch 的 Headers API 只接受 ByteString，中文等非 Latin-1 文件名会在
  // 浏览器层直接抛错。ASCII 文件名保持旧协议；非 ASCII 使用 RFC 5987 风格编码，
  // 由后端还原后再参与 source_file 格式判定和存储 key 生成。
  return /^[\x20-\x7e]*$/.test(filename) ? filename : `UTF-8''${encodeURIComponent(filename)}`;
}

async function getResponseErrorMessage(response: Response) {
  const contentType = response.headers.get("content-type") ?? "";
  const text = await response.text();

  if (contentType.includes("application/json")) {
    try {
      const payload = JSON.parse(text) as {
        detail?: string | { message?: string; reason_code?: string };
        message?: string;
      };
      if (typeof payload.detail === "string") {
        return payload.detail;
      }
      if (payload.detail?.message) {
        return payload.detail.reason_code
          ? `${payload.detail.message} (${payload.detail.reason_code})`
          : payload.detail.message;
      }
      return payload.message ?? `Request failed with ${response.status}`;
    } catch {
      return text || `Request failed with ${response.status}`;
    }
  }

  return text || `Request failed with ${response.status}`;
}

function getFileExtension(fileName: string) {
  const lastDot = fileName.lastIndexOf(".");
  if (lastDot === -1) {
    return "";
  }
  return fileName.slice(lastDot).toLowerCase();
}

function delay(ms: number, signal: AbortSignal | undefined) {
  if (ms <= 0) {
    return Promise.resolve();
  }

  return new Promise<void>((resolve, reject) => {
    const timeoutId = window.setTimeout(() => {
      signal?.removeEventListener("abort", abort);
      resolve();
    }, ms);
    const abort = () => {
      window.clearTimeout(timeoutId);
      signal?.removeEventListener("abort", abort);
      reject(new DOMException("Task polling was aborted.", "AbortError"));
    };
    if (signal) {
      if (signal.aborted) {
        abort();
        return;
      }
      signal.addEventListener("abort", abort, { once: true });
    }
  });
}

function throwIfAborted(signal: AbortSignal | undefined) {
  if (signal?.aborted) {
    throw new DOMException("Task polling was aborted.", "AbortError");
  }
}
