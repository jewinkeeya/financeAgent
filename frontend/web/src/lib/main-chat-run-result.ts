import {
  REQUIRED_ACTION_TYPES,
  type RequiredActionType,
  type TaskState,
  type VerificationStatus,
} from "@keeya/contracts";

import { buildTaskInboxDetailRoute } from "@/lib/task-inbox-routes";

const MAIN_CHAT_TASK_RESULT_REPLY_KINDS = new Set(["ocr_task", "bank_statement_task"]);
const MAIN_CHAT_TASK_RESULT_JOB_TYPES = new Set(["invoice_ocr", "bank_statement_parse"]);
const REQUIRED_ACTION_TYPE_SET = new Set<string>(REQUIRED_ACTION_TYPES);
const MAIN_CHAT_RECOMMENDED_ACTION_KEYS = new Set<string>(["contact_admin"]);
const MAIN_CHAT_ACTION_FAILURE_CODE_SET = new Set<string>([
  "token_expired",
  "version_mismatch",
  "wrong_actor",
  "forbidden",
  "validation_error",
]);

export type MainChatRecommendedActionKey = "contact_admin";
export type MainChatTaskActionDescriptionKey =
  | RequiredActionType
  | MainChatRecommendedActionKey
  | "fallback";
export type MainChatTaskActionFailureCode =
  | "token_expired"
  | "version_mismatch"
  | "wrong_actor"
  | "forbidden"
  | "validation_error";

export type MainChatRunResult = {
  actionFailureCode: MainChatTaskActionFailureCode | null;
  actionState: string | null;
  businessResultGenerated: boolean | null;
  businessTrustworthy: boolean | null;
  diagnostics: {
    promptSelectionEvidence: ObjectRecord | null;
    promptSelectionHash: string | null;
    providerErrorCode: string | null;
    providerName: string | null;
    verifierEvidence: ObjectRecord | null;
  };
  jobId: string | null;
  jobType: string | null;
  primaryReasonCode: string | null;
  recommendedAction: MainChatRecommendedActionKey | null;
  replyKind: string | null;
  requiredActionType: RequiredActionType | string | null;
  status: string | null;
  taskState: TaskState | string | null;
  verificationStatus: VerificationStatus | string | null;
};

export type MainChatTaskActionEntry = {
  actionDescriptionKey: MainChatTaskActionDescriptionKey;
  actionFailureCode: MainChatTaskActionFailureCode | null;
  anchorMessageId: string;
  businessResultGenerated: boolean | null;
  jobId: string | null;
  jobType: string | null;
  primaryHref: string;
  primaryKind: "pending" | "task_detail";
  primaryReasonCode: string | null;
  requiredActionType: RequiredActionType | string | null;
  sourceSummary: string;
  taskState: TaskState | string | null;
  verificationStatus: VerificationStatus | string | null;
};

type MainChatTaskActionEntryOptions = {
  anchorMessageId: string | null | undefined;
};

type ObjectRecord = Record<string, unknown>;

export function buildMainChatTaskActionEntry(
  rawResult: unknown,
  options: MainChatTaskActionEntryOptions,
): MainChatTaskActionEntry | null {
  const parsedResult = parseMainChatRunResult(rawResult);
  const result = readObject(rawResult);
  if (!parsedResult || !result || !options.anchorMessageId) {
    return null;
  }

  if (!isSupportedFinanceUploadResult(parsedResult.replyKind, parsedResult.jobType)) {
    return null;
  }

  if (
    !shouldRenderTaskActionEntry({
      businessResultGenerated: parsedResult.businessResultGenerated,
      requiredActionType: parsedResult.requiredActionType,
      status: parsedResult.status,
      taskState: parsedResult.taskState,
      verificationStatus: parsedResult.verificationStatus,
    })
  ) {
    return null;
  }

  const businessRefType = readText(result.business_ref_type);
  const businessRefId = readText(result.business_ref_id);
  const sourceFileId = readText(result.source_file_id);
  const hasActionToken = readText(result.action_token) !== null;
  const requiresManualAction =
    parsedResult.requiredActionType !== null ||
    parsedResult.taskState === "requires_user_action" ||
    parsedResult.status === "action_required";
  const canOpenTaskDetail =
    parsedResult.jobId !== null &&
    (!requiresManualAction ||
      parsedResult.actionState === "actionable" ||
      parsedResult.actionState === "open_latest" ||
      hasActionToken);

  // 中文注释：这里显式白名单化 RUN_FINISHED.result，只把展示和跳转所需字段放入
  // React state；后端的一次性执行令牌只读存在性，不保存原文，权限细节和候选财务字段也
  // 不能进入 Main Chat 卡片 props，避免聊天页成为业务真相源或泄露可执行凭据。
  return {
    actionDescriptionKey: readActionDescriptionKey(
      parsedResult.requiredActionType,
      parsedResult.recommendedAction,
    ),
    actionFailureCode: parsedResult.actionFailureCode,
    anchorMessageId: options.anchorMessageId,
    businessResultGenerated: parsedResult.businessResultGenerated,
    jobId: parsedResult.jobId,
    jobType: parsedResult.jobType,
    primaryHref: canOpenTaskDetail && parsedResult.jobId
      ? buildTaskInboxDetailRoute(parsedResult.jobId, "desktop", { refType: "job" })
      : "/app/pending",
    primaryKind: canOpenTaskDetail ? "task_detail" : "pending",
    primaryReasonCode: parsedResult.primaryReasonCode,
    requiredActionType: parsedResult.requiredActionType,
    sourceSummary:
      readText(readObject(result.preview)?.file_name) ??
      readText(result.file_name) ??
      readText(result.source_file_name) ??
      buildSourceSummary(businessRefType, businessRefId, sourceFileId) ??
      parsedResult.jobId ??
      "",
    taskState: parsedResult.taskState,
    verificationStatus: parsedResult.verificationStatus,
  };
}

export function parseMainChatRunResult(rawResult: unknown): MainChatRunResult | null {
  const result = readObject(rawResult);
  if (!result) {
    return null;
  }
  const preview = readObject(result.preview);
  const promptSelection =
    readObject(result.prompt_selection) ?? readObject(result.prompt_selection_evidence);
  const verifierEvidence =
    readObject(result.verifier_evidence) ?? readObject(promptSelection?.verifier_evidence);
  const actionState = readText(result.action_state) ?? readText(preview?.action_state);
  const providerErrorCode = readText(result.provider_error_code);
  const primaryReasonCode =
    readText(result.primary_reason_code) ??
    readText(preview?.primary_reason_code) ??
    readVerifierReasonCode(providerErrorCode);

  // 中文注释：diagnostics 仅供调试/审计展示，不能参与跳转、业务完成状态或
  // action card 可执行性判断；Main Chat 的业务入口只读取白名单 UI-driving 字段。
  return {
    actionFailureCode:
      readActionFailureCode(result.action_failure_code) ??
      readActionFailureCode(preview?.action_failure_code) ??
      deriveActionFailureCode(actionState, primaryReasonCode, readText(result.stale_reason)),
    actionState,
    businessResultGenerated: readBoolean(preview?.business_result_generated),
    businessTrustworthy: readBoolean(result.business_trustworthy),
    diagnostics: {
      promptSelectionEvidence: promptSelection,
      promptSelectionHash:
        readText(result.prompt_selection_hash) ??
        readText(promptSelection?.content_hash) ??
        readText(promptSelection?.layer_hash),
      providerErrorCode,
      providerName: readText(result.provider_name),
      verifierEvidence,
    },
    jobId: readText(result.job_id),
    jobType: readText(result.job_type),
    primaryReasonCode,
    recommendedAction: readRecommendedAction(
      readText(result.recommended_action) ?? readText(preview?.recommended_action),
    ),
    replyKind: readText(result.reply_kind),
    requiredActionType:
      readText(result.required_action_type) ?? readText(preview?.required_action_type),
    status: readText(result.status) ?? readText(preview?.status),
    taskState: readText(result.task_state) ?? readText(preview?.task_state),
    verificationStatus:
      readText(result.verification_status) ?? readText(preview?.verification_status),
  };
}

function isSupportedFinanceUploadResult(replyKind: string | null, jobType: string | null) {
  return (
    (replyKind !== null && MAIN_CHAT_TASK_RESULT_REPLY_KINDS.has(replyKind)) ||
    (jobType !== null && MAIN_CHAT_TASK_RESULT_JOB_TYPES.has(jobType))
  );
}

function shouldRenderTaskActionEntry({
  businessResultGenerated,
  requiredActionType,
  status,
  taskState,
  verificationStatus,
}: {
  businessResultGenerated: boolean | null;
  requiredActionType: string | null;
  status: string | null;
  taskState: string | null;
  verificationStatus: string | null;
}) {
  if (requiredActionType) {
    return true;
  }
  if (taskState === "requires_user_action" || status === "action_required") {
    return true;
  }
  return (
    businessResultGenerated === false &&
    (status === "failed" || verificationStatus === "FAIL")
  );
}

function readActionDescriptionKey(
  requiredActionType: string | null,
  recommendedAction: MainChatRecommendedActionKey | null,
): MainChatTaskActionDescriptionKey {
  if (requiredActionType && REQUIRED_ACTION_TYPE_SET.has(requiredActionType)) {
    return requiredActionType as RequiredActionType;
  }
  if (requiredActionType && MAIN_CHAT_RECOMMENDED_ACTION_KEYS.has(requiredActionType)) {
    // 中文注释：`contact_admin` 这类值只用于 Main Chat 的下一步展示，
    // 不能被提升成 shared contract 的可执行 action token 类型。
    return requiredActionType as MainChatRecommendedActionKey;
  }
  if (recommendedAction) {
    return recommendedAction;
  }
  return "fallback";
}

function readRecommendedAction(value: string | null): MainChatRecommendedActionKey | null {
  if (value && MAIN_CHAT_RECOMMENDED_ACTION_KEYS.has(value)) {
    return value as MainChatRecommendedActionKey;
  }
  return null;
}

function readVerifierReasonCode(providerErrorCode: string | null) {
  return providerErrorCode === "verifier_unavailable" ? providerErrorCode : null;
}

function deriveActionFailureCode(
  actionState: string | null,
  primaryReasonCode: string | null,
  staleReason: string | null,
): MainChatTaskActionFailureCode | null {
  if (actionState === "expired" || staleReason === "token_expired") {
    return "token_expired";
  }
  if (actionState === "open_latest" || staleReason === "version_mismatch") {
    return "version_mismatch";
  }
  if (actionState === "not_allowed" || staleReason === "wrong_actor") {
    return "wrong_actor";
  }
  if (actionState === "readonly" || staleReason === "forbidden") {
    return "forbidden";
  }
  if (primaryReasonCode === "validation_error") {
    return "validation_error";
  }
  return null;
}

function readActionFailureCode(value: unknown): MainChatTaskActionFailureCode | null {
  const code = readText(value);
  if (code && MAIN_CHAT_ACTION_FAILURE_CODE_SET.has(code)) {
    return code as MainChatTaskActionFailureCode;
  }
  return null;
}

function buildSourceSummary(
  businessRefType: string | null,
  businessRefId: string | null,
  sourceFileId: string | null,
) {
  if (businessRefType && businessRefId) {
    return `${businessRefType} - ${businessRefId}`;
  }
  if (sourceFileId) {
    return `source_file - ${sourceFileId}`;
  }
  return null;
}

function readObject(value: unknown): ObjectRecord | null {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as ObjectRecord;
  }
  return null;
}

function readText(value: unknown) {
  if (typeof value !== "string") {
    return null;
  }
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function readBoolean(value: unknown) {
  return typeof value === "boolean" ? value : null;
}
