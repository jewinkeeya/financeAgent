import type {
  ApprovalApproveRequestContract,
  ApprovalCloseRequestContract,
  ApprovalListScope as ApprovalListScopeContract,
  ApprovalRejectRequestContract,
  ApprovalReturnRequestContract,
  ApprovalSupplementRequestContract,
  ApprovalTicketDetailResponseContract,
  ApprovalTicketListResponseContract,
  ApprovalWorkflowResponseContract,
} from "@keeya/contracts";

import { buildApiUrl, readStoredSessionId, requestJson } from "@/lib/api-client";

// 中文注释：审批详情和审批动作的浏览器请求会先经过 `/finance-api` 网关，
// 这里必须保留 FastAPI 注册的 `/api/approvals` 前缀；如果省略 `/api`，
// 网关会把请求转到后端不存在的 `/approvals/**`，导致详情页误判为 Not Found。
const APPROVAL_API_PATH_PREFIX = "/api/approvals";

export type ApprovalListScope = ApprovalListScopeContract;
export type ApprovalTicketListOptions = {
  page?: number;
  pageSize?: number;
  scope?: ApprovalListScope;
  search?: string;
};
export type ApprovalDraftActionRequest = {
  amount_minor?: number;
  purpose_description?: string;
  ticket_version: number;
};
export type ApprovalDraftEvidenceReviewRequest = {
  reviewed_fields: Record<string, unknown>;
  ticket_version: number;
};
export type ApprovalDetailActionId = "approve" | "reject" | "return";
export type ApprovalDetailAction = {
  backendActionType: "approval.approve" | "approval.request_more_info" | "approval.reject";
  id: ApprovalDetailActionId;
  labelKey: "approve" | "reject" | "returnAction";
  requiresComment: boolean;
  variant: "default" | "outline";
};
export type ApprovalReturnTargetNode = "applicant_supplement" | "department_review";
export type ApprovalReturnTargetOption = {
  labelKey: "returnTargetApplicant" | "returnTargetDepartmentReview";
  value: ApprovalReturnTargetNode;
};

// 三端审批详情只允许消费这一组动作定义，按钮顺序、后端 action_type 和禁用规则
// 不能在页面组件里各写一份，否则 Teams/Web/Desktop 很容易在 request_more_info
// 这类正式动作上出现语义漂移。
export const APPROVAL_DETAIL_ACTIONS: readonly ApprovalDetailAction[] = [
  {
    backendActionType: "approval.approve",
    id: "approve",
    // 中文注释：approve 动作必须对所有审批单类型通用，
    // 这里只返回纯动作词，避免详情页把报销单错误表达成“批准购买”。
    labelKey: "approve",
    requiresComment: false,
    variant: "default",
  },
  {
    backendActionType: "approval.reject",
    id: "reject",
    labelKey: "reject",
    requiresComment: false,
    variant: "outline",
  },
  {
    backendActionType: "approval.request_more_info",
    id: "return",
    // 中文注释：后端仍通过 request_more_info 暴露可退回能力，但页面文案统一为 Return。
    // 这样既能移除旧按钮名，又不破坏已有权限和 action token 投影。
    labelKey: "returnAction",
    requiresComment: true,
    variant: "outline",
  },
];

const DEFAULT_APPROVAL_LIST_OPTIONS = {
  page: 1,
  pageSize: 20,
  scope: "all" as ApprovalListScope,
};
const approvalListRequestDeduper = new Map<
  string,
  Promise<ApprovalTicketListResponseContract>
>();
const approvalDetailRequestDeduper = new Map<
  string,
  Promise<ApprovalTicketDetailResponseContract>
>();

export function getApprovalDetailActions(detail: ApprovalTicketDetailResponseContract) {
  const backendActions = readWorkflowStringList(detail.workflow_context, "available_actions");
  const actionTokenValid = readWorkflowBoolean(detail.workflow_context, "action_token_valid");
  if (actionTokenValid === false) {
    return [];
  }
  return APPROVAL_DETAIL_ACTIONS.filter((action) =>
    backendActions.includes(action.backendActionType),
  );
}

export function canCloseApprovalDetail(detail: ApprovalTicketDetailResponseContract) {
  return readWorkflowStringList(detail.workflow_context, "available_actions").includes(
    "approval.close",
  );
}

export function buildApprovalReturnTargetOptions(
  detail: ApprovalTicketDetailResponseContract,
): ApprovalReturnTargetOption[] {
  const options: ApprovalReturnTargetOption[] = [
    {
      labelKey: "returnTargetApplicant",
      value: "applicant_supplement",
    },
  ];
  const hasPassedDepartmentReview = detail.action_logs.some(
    (log) => log.node_code === "department_review" && log.action.toLowerCase().includes("approve"),
  );
  // 中文注释：只有财务节点且该单已经真实经过部门负责人时，才允许退回部门复审。
  // 这样下拉框不会把未经过的节点展示成可退回目标。
  if (detail.ticket.current_node === "finance_review" && hasPassedDepartmentReview) {
    options.push({
      labelKey: "returnTargetDepartmentReview",
      value: "department_review",
    });
  }
  return options;
}

export function buildApprovalDetailPath(ticketId: string) {
  return `${APPROVAL_API_PATH_PREFIX}/${encodeURIComponent(ticketId)}`;
}

export function buildApprovalListPath(options: ApprovalTicketListOptions = {}) {
  const mergedOptions = { ...DEFAULT_APPROVAL_LIST_OPTIONS, ...options };
  const params = new URLSearchParams({
    page: String(mergedOptions.page),
    page_size: String(mergedOptions.pageSize),
    scope: mergedOptions.scope,
  });
  if (mergedOptions.search?.trim()) {
    params.set("search", mergedOptions.search.trim());
  }
  return `${APPROVAL_API_PATH_PREFIX}?${params.toString()}`;
}

export function buildApprovalApprovePath(ticketId: string) {
  return `${buildApprovalDetailPath(ticketId)}/approve`;
}

export function buildApprovalRejectPath(ticketId: string) {
  return `${buildApprovalDetailPath(ticketId)}/reject`;
}

export function buildApprovalReturnPath(ticketId: string) {
  return `${buildApprovalDetailPath(ticketId)}/return`;
}

export function buildApprovalSupplementPath(ticketId: string) {
  return `${buildApprovalDetailPath(ticketId)}/supplement`;
}

export function buildApprovalClosePath(ticketId: string) {
  return `${buildApprovalDetailPath(ticketId)}/close`;
}

export function buildApprovalDraftSubmitPath(ticketId: string) {
  return `${APPROVAL_API_PATH_PREFIX}/drafts/${encodeURIComponent(ticketId)}/submit`;
}

export function buildApprovalDraftSavePath(ticketId: string) {
  return `${APPROVAL_API_PATH_PREFIX}/drafts/${encodeURIComponent(ticketId)}/save`;
}

export function buildApprovalDraftDeletePath(ticketId: string) {
  return `${APPROVAL_API_PATH_PREFIX}/drafts/${encodeURIComponent(ticketId)}/delete`;
}

export function buildApprovalDraftEvidenceReviewPath(ticketId: string, sourceFileId: string) {
  return `${APPROVAL_API_PATH_PREFIX}/drafts/${encodeURIComponent(ticketId)}/evidence/${encodeURIComponent(sourceFileId)}/review`;
}

export function buildApprovalEventsWebSocketUrl(_ticketId?: string) {
  // 历史实现把 ticket_id 写进 WebSocket 路径，导致每个详情页都要单独建连。
  // 当前实时通道固定为全局入口，具体审批单通过 subscribe 消息授权订阅。
  const baseUrl = buildApiUrl(`${APPROVAL_API_PATH_PREFIX}/events`);
  const sessionId = readStoredSessionId();
  const websocketUrl = baseUrl.replace(/^http/i, "ws");
  if (!sessionId) {
    return websocketUrl;
  }
  const connector = websocketUrl.includes("?") ? "&" : "?";
  return `${websocketUrl}${connector}session_id=${encodeURIComponent(sessionId)}`;
}

export async function fetchApprovalDetail(ticketId: string) {
  // 审批详情页统一走正式 detail API，
  // 页面上的规则命中、动作日志和 workflow_context 都必须来自同一份后端聚合结果。
  const requestPath = buildApprovalDetailPath(ticketId);
  const inFlightRequest = approvalDetailRequestDeduper.get(requestPath);
  if (inFlightRequest) {
    return inFlightRequest;
  }
  // 详情页在 Vite development + React Strict Mode 下会重复 mount effect。
  // 这里仅复用“正在飞行”的同一路径请求，完成后立即删除；用户动作后的 reloadDetail
  // 仍会重新回源，不会把旧审批状态缓存成业务真相。
  const requestPromise = requestJson<ApprovalTicketDetailResponseContract>(requestPath).finally(
    () => {
      approvalDetailRequestDeduper.delete(requestPath);
    },
  );
  approvalDetailRequestDeduper.set(requestPath, requestPromise);
  return requestPromise;
}

export async function fetchApprovalTickets(options: ApprovalTicketListOptions = {}) {
  // AI 编辑注释：Approvals 列表页必须读取审批对象列表 API，而不是 Pending 队列。
  // Pending 只表达“当前可推进动作”，不能覆盖我提交的、我审批过的或只读回看场景。
  const requestPath = buildApprovalListPath(options);
  const inFlightRequest = approvalListRequestDeduper.get(requestPath);
  if (inFlightRequest) {
    return inFlightRequest;
  }
  // AI 编辑注释：React Strict Mode（严格模式）在开发环境会重复触发 mount effect，
  // Approvals 页面因此会在同一时刻并发发出两条完全相同的列表请求。
  // 这里按请求路径做“仅 in-flight 去重”：同 key 的第二个调用复用首个 Promise，
  // 请求完成后立即移除，不改变下一次真实刷新行为，也不引入旧数据缓存污染。
  const requestPromise = requestJson<ApprovalTicketListResponseContract>(requestPath).finally(
    () => {
      approvalListRequestDeduper.delete(requestPath);
    },
  );
  approvalListRequestDeduper.set(requestPath, requestPromise);
  return requestPromise;
}

export async function approveApprovalTicket(
  ticketId: string,
  payload: ApprovalApproveRequestContract,
) {
  return requestJson<ApprovalWorkflowResponseContract>(buildApprovalApprovePath(ticketId), {
    body: payload,
    method: "POST",
  });
}

export async function rejectApprovalTicket(
  ticketId: string,
  payload: ApprovalRejectRequestContract,
) {
  return requestJson<ApprovalWorkflowResponseContract>(buildApprovalRejectPath(ticketId), {
    body: payload,
    method: "POST",
  });
}

export async function returnApprovalTicket(
  ticketId: string,
  payload: ApprovalReturnRequestContract,
) {
  return requestJson<ApprovalWorkflowResponseContract>(buildApprovalReturnPath(ticketId), {
    body: payload,
    method: "POST",
  });
}

export async function supplementApprovalTicket(
  ticketId: string,
  payload: ApprovalSupplementRequestContract,
) {
  // 申请人补件重新提交走正式 supplement API；金额、用途和凭证引用一起交给后端状态机校验。
  return requestJson<ApprovalWorkflowResponseContract>(buildApprovalSupplementPath(ticketId), {
    body: payload,
    method: "POST",
  });
}

export async function closeApprovalTicket(
  ticketId: string,
  payload: ApprovalCloseRequestContract,
) {
  // close 动作用来收口已完成审批单的归档节点，
  // 前端不在本地伪造“已归档”状态，而是等待后端返回最新 workflow 响应后再刷新详情。
  return requestJson<ApprovalWorkflowResponseContract>(buildApprovalClosePath(ticketId), {
    body: payload,
    method: "POST",
  });
}

export async function submitApprovalDraftTicket(
  ticketId: string,
  payload: ApprovalDraftActionRequest,
) {
  // 草稿详情页提交仍走后端 canonical draft submit API。
  // 前端只传当前 ticket_version，正式状态推进、证据门禁和权限判断都留在后端。
  return requestJson<ApprovalWorkflowResponseContract>(buildApprovalDraftSubmitPath(ticketId), {
    body: payload,
    method: "POST",
  });
}

export async function saveApprovalDraftTicket(
  ticketId: string,
  payload: ApprovalDraftActionRequest,
) {
  // 保存草稿只持久化申请人在详情页调整的金额和用途说明。
  // 它不推进正式审批状态机，成功后页面会重新读取 canonical detail 拿到新版本号。
  return requestJson<unknown>(buildApprovalDraftSavePath(ticketId), {
    body: payload,
    method: "POST",
  });
}

export async function reviewApprovalDraftEvidence(
  ticketId: string,
  sourceFileId: string,
  payload: ApprovalDraftEvidenceReviewRequest,
) {
  // AI 编辑注释：Review 保存的是审批草稿里的凭证字段，不是 OCR confirmed 回写。
  // 成功后调用方必须回源刷新 detail，拿后端重算后的金额和 ticket_version。
  return requestJson<unknown>(buildApprovalDraftEvidenceReviewPath(ticketId, sourceFileId), {
    body: payload,
    method: "POST",
  });
}

export async function deleteApprovalDraftTicket(
  ticketId: string,
  payload: ApprovalDraftActionRequest,
) {
  // 删除草稿是软删除动作：后端保留记录和审计日志，列表读取再过滤。
  // 这里不在前端直接移除任何业务真相，只等待 API 成功后返回列表页。
  return requestJson<unknown>(buildApprovalDraftDeletePath(ticketId), {
    body: payload,
    method: "POST",
  });
}

function readWorkflowStringList(
  workflowContext: ApprovalTicketDetailResponseContract["workflow_context"],
  key: string,
) {
  const value = workflowContext?.[key];
  if (!Array.isArray(value)) {
    return [];
  }
  return value.filter((item): item is string => typeof item === "string" && item.trim() !== "");
}

function readWorkflowBoolean(
  workflowContext: ApprovalTicketDetailResponseContract["workflow_context"],
  key: string,
) {
  const value = workflowContext?.[key];
  return typeof value === "boolean" ? value : null;
}
