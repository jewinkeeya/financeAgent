import type { ApprovalTicketDetailResponseContract } from "@keeya/contracts";

import { formatIsoDateTime } from "@/lib/approvals-display";

export type ApprovalProgressStepStatus = "completed" | "current" | "pending" | "terminal";

export type ApprovalProgressStep = {
  actor: string | null;
  decision: string | null;
  key: string;
  label: string;
  meta: string | null;
  srStatus: string;
  status: ApprovalProgressStepStatus;
};

type ApprovalTimelineTranslationKey =
  | "timelineActorDepartmentApprover"
  | "timelineActorFinanceApprover"
  | "timelineActorOwnerApprover"
  | "timelineStepDepartmentReview"
  | "timelineStepFinanceReview"
  | "timelineStepFinished"
  | "timelineStepOwnerReview"
  | "timelineDecisionApproved"
  | "timelineDecisionClosed"
  | "timelineDecisionRejected"
  | "timelineDecisionReturned"
  | "timelineDecisionSubmitted"
  | "timelineStepStatusCompleted"
  | "timelineStepStatusCurrent"
  | "timelineStepStatusPending"
  | "timelineStepSubmitted"
  | "timelineWaitingApplicantResubmission"
  | "timelineWaitingDepartmentApproval"
  | "timelineWaitingDepartmentReApproval"
  | "timelineWaitingFinanceApproval"
  | "timelineWaitingFinanceReApproval"
  | "timelineWaitingOwnerApproval";

type ApprovalTimelineTranslator = (key: ApprovalTimelineTranslationKey) => string;

export function buildApprovalProgressSteps({
  applicantLabel,
  detail,
  locale,
  t,
}: {
  applicantLabel: string;
  detail: ApprovalTicketDetailResponseContract;
  locale: string;
  t: ApprovalTimelineTranslator;
}): ApprovalProgressStep[] {
  const stepKeys = buildApprovalProgressStepKeys(detail);
  const currentStepKey = resolveCurrentApprovalProgressStepKey(detail);
  const currentStepIndex = stepKeys.indexOf(currentStepKey);
  const terminalStatus = ["approved", "rejected", "closed"].includes(detail.ticket.status);
  const isApplicantResubmissionPending = isReturnedToApplicant(detail);
  const isDepartmentReApprovalPending = isReturnedToDepartmentReview(detail);
  const isFinanceReApprovalPending = isReviewReApprovalPending(detail, "finance_review");
  const stepTimeByKey = buildApprovalProgressStepTimeMap(detail, locale);
  const stepDecisionByKey = buildApprovalProgressStepDecisionMap(detail, t);
  const handledStepKeys = new Set(stepDecisionByKey.keys());

  // 中文注释：审批详情时间线只能把 action log 当成“某一步已经发生”的正式依据。
  // `workflow_context.updated_at` 只是对象快照更新时间，不能再被偷换成“当前节点已处理时间”，
  // 否则 draft / 未处理节点会在 UI 上看起来像已经审批过，直接违背审批追溯语义。
  return stepKeys.map((stepKey, index) => {
    const status = resolveApprovalProgressStepStatus({
      currentStepIndex,
      handledStepKeys,
      index,
      stepKey,
      terminalStatus,
    });
    const visibleMeta =
      (isApplicantResubmissionPending && stepKey === "submitted")
      || (isDepartmentReApprovalPending && stepKey === "department_review")
      || (isFinanceReApprovalPending && stepKey === "finance_review")
        ? null
        : stepTimeByKey.get(stepKey) ?? null;
    return {
      actor: resolveApprovalProgressStepActor({
        applicantLabel,
        detail,
        status,
        stepKey,
      }),
      decision: resolveApprovalProgressStepDecision({
        decisionByKey: stepDecisionByKey,
        isApplicantResubmissionPending,
        isDepartmentReApprovalPending,
        isFinanceReApprovalPending,
        status,
        stepKey,
        t,
      }),
      key: stepKey,
      label: getApprovalProgressStepLabel(stepKey, t),
      // 中文注释：时间线的可见第三行现在只承载真实 acted_at，
      // 也就是“这一步确实发生过”的审计时间。
      // current / pending / terminal 这类状态语义继续保留，但改走 srStatus 给无障碍技术读取，
      // 避免页面上再出现和圆点样式重复的 Pending / Waiting 文案。
      meta: visibleMeta,
      srStatus: getApprovalProgressStatusLabel(status, t),
      status,
    };
  });
}

function buildApprovalProgressStepDecisionMap(
  detail: ApprovalTicketDetailResponseContract,
  t: ApprovalTimelineTranslator,
) {
  const stepDecisionByKey = new Map<string, string>();
  for (const log of detail.action_logs) {
    const stepKey = getApprovalProgressStepKeyForActionLog(log);
    const decisionLabel = getApprovalProgressDecisionLabel(log.action, t);
    if (decisionLabel) {
      // 中文注释：同一节点理论上只会有一个正式决策；若出现重试日志，
      // 后写入的 action log 更接近最终审计结果，所以这里允许后者覆盖前者。
      stepDecisionByKey.set(stepKey, decisionLabel);
      if (["approved", "rejected"].includes(detail.ticket.status)) {
        stepDecisionByKey.set("finished", decisionLabel);
      }
    }
  }
  const closedTerminalDecisionLabel = buildClosedTerminalDecisionLabel(detail, t);
  if (closedTerminalDecisionLabel) {
    // 已关闭审批单的 finished 节点表达“最终审批结论 + 已归档”，
    // 不能被 approval.close 的操作者和 Closed 文案覆盖。
    stepDecisionByKey.set("finished", closedTerminalDecisionLabel);
  }
  return stepDecisionByKey;
}

function buildApprovalProgressStepKeys(detail: ApprovalTicketDetailResponseContract) {
  if (isReturnedToApplicant(detail)) {
    return ["submitted"];
  }
  if (isReturnedToDepartmentReview(detail)) {
    return ["submitted", "department_review"];
  }
  const shouldIncludeDepartmentReview = isDepartmentReviewStepRequired(detail);
  // 中文注释：owner 节点是否出现，继续遵循现有前端收敛口径：
  // 只要当前节点、历史动作日志或 owner 阈值任一表明它可能存在，就把它纳入时间线。
  // 本次修复只收口“时间/状态文案”误判，不额外扩大节点推断规则的业务范围。
  const shouldIncludeOwnerReview =
    detail.ticket.current_node === "owner_review"
    || detail.action_logs.some((log) => log.node_code === "owner_review")
    || isOwnerReviewLikelyRequired(detail);
  return [
    "submitted",
    ...(shouldIncludeDepartmentReview ? ["department_review"] : []),
    "finance_review",
    ...(shouldIncludeOwnerReview ? ["owner_review"] : []),
    "finished",
  ];
}

function isDepartmentReviewStepRequired(detail: ApprovalTicketDetailResponseContract) {
  if (
    detail.ticket.current_node === "department_review"
    || detail.action_logs.some((log) => log.node_code === "department_review")
  ) {
    return true;
  }
  const explicitRequirement = readBoolean(detail.workflow_context?.requires_department_review);
  if (explicitRequirement !== null) {
    return explicitRequirement;
  }
  // 当前数据模型必须由 requires_department_review、current_node 或 action log 明确表达部门审批。
  // 前端不再根据单据类型猜测旧流程，缺失字段的数据应在数据库侧修正为正确形态。
  return false;
}

function isOwnerReviewLikelyRequired(detail: ApprovalTicketDetailResponseContract) {
  const ownerApprovalAmountLimit = readNumber(detail.workflow_context?.owner_approval_amount_limit);
  return ownerApprovalAmountLimit != null && detail.ticket.amount_minor > ownerApprovalAmountLimit;
}

function resolveCurrentApprovalProgressStepKey(detail: ApprovalTicketDetailResponseContract) {
  if (isReturnedToApplicant(detail)) {
    return "submitted";
  }
  if (["approved", "rejected", "closed"].includes(detail.ticket.status)) {
    return "finished";
  }
  if (detail.ticket.current_node === "department_review") {
    return "department_review";
  }
  if (detail.ticket.current_node === "owner_review") {
    return "owner_review";
  }
  if (detail.ticket.current_node === "finance_review") {
    return "finance_review";
  }
  return "submitted";
}

function buildApprovalProgressStepTimeMap(
  detail: ApprovalTicketDetailResponseContract,
  locale: string,
) {
  const stepTimeByKey = new Map<string, string>();
  for (const log of detail.action_logs) {
    const stepKey = getApprovalProgressStepKeyForActionLog(log);
    if (!stepTimeByKey.has(stepKey)) {
      stepTimeByKey.set(stepKey, formatIsoDateTime(log.acted_at, locale));
    }
    if (["approved", "rejected", "closed"].includes(detail.ticket.status)) {
      stepTimeByKey.set("finished", formatIsoDateTime(log.acted_at, locale));
    }
  }
  return stepTimeByKey;
}

function getApprovalProgressStepKeyForActionLog(
  log: ApprovalTicketDetailResponseContract["action_logs"][number],
) {
  const normalizedAction = log.action.toLowerCase();
  if (
    normalizedAction.includes("close")
    || ["approval_completed", "closed", "archived"].includes(log.node_code)
  ) {
    return "finished";
  }
  if (normalizedAction.includes("submit")) {
    return "submitted";
  }
  if (["department_review", "finance_review", "owner_review"].includes(log.node_code)) {
    return log.node_code;
  }
  return "submitted";
}

function getApprovalProgressDecisionLabel(
  action: string,
  t: ApprovalTimelineTranslator,
) {
  const normalizedAction = action.toLowerCase();
  if (normalizedAction.includes("submit")) {
    return t("timelineDecisionSubmitted");
  }
  if (normalizedAction.includes("reject")) {
    return t("timelineDecisionRejected");
  }
  if (normalizedAction.includes("return") || normalizedAction.includes("request_more_info")) {
    return t("timelineDecisionReturned");
  }
  if (normalizedAction.includes("close")) {
    return t("timelineDecisionClosed");
  }
  if (normalizedAction.includes("approve")) {
    return t("timelineDecisionApproved");
  }
  return null;
}

function resolveApprovalProgressStepStatus({
  currentStepIndex,
  handledStepKeys,
  index,
  stepKey,
  terminalStatus,
}: {
  currentStepIndex: number;
  handledStepKeys: Set<string>;
  index: number;
  stepKey: string;
  terminalStatus: boolean;
}): ApprovalProgressStepStatus {
  if (terminalStatus && stepKey === "finished") {
    return "terminal";
  }
  if (index === currentStepIndex) {
    return "current";
  }
  if (handledStepKeys.has(stepKey)) {
    return "completed";
  }
  if (index < currentStepIndex) {
    return "completed";
  }
  return "pending";
}

function getApprovalProgressStepLabel(stepKey: string, t: ApprovalTimelineTranslator) {
  if (stepKey === "submitted") {
    return t("timelineStepSubmitted");
  }
  if (stepKey === "department_review") {
    return t("timelineStepDepartmentReview");
  }
  if (stepKey === "finance_review") {
    return t("timelineStepFinanceReview");
  }
  if (stepKey === "owner_review") {
    return t("timelineStepOwnerReview");
  }
  return t("timelineStepFinished");
}

function getApprovalProgressStatusLabel(
  status: ApprovalProgressStepStatus,
  t: ApprovalTimelineTranslator,
) {
  // 中文注释：这里返回的是给屏幕阅读器等无障碍通道使用的状态语义，
  // 不再直接作为页面可见副文案渲染。
  // 这样既能保留“当前待处理 / 等待前序 / 已完成”的可读状态，
  // 又不会在视觉上和节点圆点、连线的状态表达重复。
  if (status === "completed" || status === "terminal") {
    return t("timelineStepStatusCompleted");
  }
  if (status === "current") {
    return t("timelineStepStatusCurrent");
  }
  return t("timelineStepStatusPending");
}

function resolveApprovalProgressStepActor({
  applicantLabel,
  detail,
  status,
  stepKey,
}: {
  applicantLabel: string;
  detail: ApprovalTicketDetailResponseContract;
  status: ApprovalProgressStepStatus;
  stepKey: string;
}) {
  const actorLabelsByStep = readTimelineActorLabelMap(detail.workflow_context);
  const mappedLabel = actorLabelsByStep[stepKey];

  if (stepKey === "submitted") {
    return applicantLabel;
  }
  if (["department_review", "finance_review", "owner_review"].includes(stepKey)) {
    // 中文注释：审批详情时间线里的 actor 表示“这一步实际由谁处理过”，不是“理论上将由哪个角色处理”。
    // 因此 review 节点在 current / pending 态必须保持空值；只有 action log 已经落地、后端也给出 step 对应 actor 时，
    // 前端才显示审批人员，避免把尚未发生的审批误画成已经存在的审批人。
    if (status !== "completed" && status !== "terminal") {
      return null;
    }
    return mappedLabel ?? null;
  }

  if (stepKey === "finished" && detail.ticket.status === "closed") {
    const closedTerminalDecisionActorLabel = resolveClosedTerminalDecisionActorLabel({
      actorLabelsByStep,
      applicantLabel,
      detail,
    });
    if (closedTerminalDecisionActorLabel) {
      return closedTerminalDecisionActorLabel;
    }
  }

  // 中文注释：finished 不是固定责任角色；只有后端 action log 已经解析出最后 actor 时才显示。
  // 未完成态下继续显示空值，避免把“流程终点”错误渲染成某个虚构人员。
  return status === "terminal" ? mappedLabel ?? null : null;
}

function resolveApprovalProgressStepDecision({
  decisionByKey,
  isApplicantResubmissionPending,
  isDepartmentReApprovalPending,
  isFinanceReApprovalPending,
  status,
  stepKey,
  t,
}: {
  decisionByKey: Map<string, string>;
  isApplicantResubmissionPending: boolean;
  isDepartmentReApprovalPending: boolean;
  isFinanceReApprovalPending: boolean;
  status: ApprovalProgressStepStatus;
  stepKey: string;
  t: ApprovalTimelineTranslator;
}) {
  if (status === "current" && stepKey === "submitted" && isApplicantResubmissionPending) {
    return t("timelineWaitingApplicantResubmission");
  }
  if (status === "current" && stepKey === "department_review" && isDepartmentReApprovalPending) {
    return t("timelineWaitingDepartmentReApproval");
  }
  if (status === "current" && stepKey === "finance_review" && isFinanceReApprovalPending) {
    return t("timelineWaitingFinanceReApproval");
  }
  const loggedDecision = decisionByKey.get(stepKey);
  if (loggedDecision) {
    return loggedDecision;
  }
  // 中文注释：当前节点尚无 action log 时，要明确告诉审批人“正在等待这一步决策”。
  // 这不是审批结果，只是流程停留态；等 action log 落地后会自动替换成 Approved/Rejected/Returned。
  if (status !== "current") {
    return null;
  }
  if (stepKey === "department_review") {
    return t("timelineWaitingDepartmentApproval");
  }
  if (stepKey === "finance_review") {
    return t("timelineWaitingFinanceApproval");
  }
  if (stepKey === "owner_review") {
    return t("timelineWaitingOwnerApproval");
  }
  return null;
}

function isReturnedToApplicant(detail: ApprovalTicketDetailResponseContract) {
  return (
    detail.ticket.status === "pending_supplemental"
    && detail.ticket.current_node === "applicant_supplement"
  );
}

function buildClosedTerminalDecisionLabel(
  detail: ApprovalTicketDetailResponseContract,
  t: ApprovalTimelineTranslator,
) {
  if (detail.ticket.status !== "closed") {
    return null;
  }
  const decisionLog = findLastApprovalDecisionLog(detail);
  if (!decisionLog) {
    return null;
  }
  const decisionLabel = getClosedTerminalDecisionText(decisionLog.action, t);
  if (!decisionLabel) {
    return null;
  }
  // 关闭后的结束节点需要同时保留业务决策和归档状态，例如 “Approved & closed”。
  // 这里不把 approval.close 当成新的审批结论，避免关闭人覆盖最后审批人。
  return `${decisionLabel} & ${t("timelineDecisionClosed").toLowerCase()}`;
}

function getClosedTerminalDecisionText(
  action: string,
  t: ApprovalTimelineTranslator,
) {
  const normalizedAction = action.toLowerCase();
  if (normalizedAction.includes("reject")) {
    // 结束节点按产品要求展示短决策词 “Reject & closed”，复用 approval 命名空间已有按钮短文案。
    // 这里不扩宽 timeline helper 的公开翻译键类型，避免所有进度线调用方被迫补充无关键。
    return (t as (key: string) => string)("reject");
  }
  if (normalizedAction.includes("approve")) {
    return t("timelineDecisionApproved");
  }
  return null;
}

function resolveClosedTerminalDecisionActorLabel({
  actorLabelsByStep,
  applicantLabel,
  detail,
}: {
  actorLabelsByStep: Record<string, string>;
  applicantLabel: string;
  detail: ApprovalTicketDetailResponseContract;
}) {
  const decisionLog = findLastApprovalDecisionLog(detail);
  if (!decisionLog) {
    return null;
  }
  const decisionStepKey = getApprovalProgressStepKeyForActionLog(decisionLog);
  return actorLabelsByStep[decisionStepKey] ?? decisionLog.approver_id ?? applicantLabel;
}

function findLastApprovalDecisionLog(detail: ApprovalTicketDetailResponseContract) {
  return [...detail.action_logs].reverse().find((log) => {
    const normalizedAction = log.action.toLowerCase();
    return normalizedAction.includes("approve") || normalizedAction.includes("reject");
  }) ?? null;
}

function isReturnedToDepartmentReview(detail: ApprovalTicketDetailResponseContract) {
  return (
    detail.ticket.status === "pending_department_head"
    && detail.ticket.current_node === "department_review"
    && detail.action_logs.some(
      (log) => log.node_code === "finance_review" && log.action.toLowerCase().includes("return"),
    )
  );
}

function isReviewReApprovalPending(
  detail: ApprovalTicketDetailResponseContract,
  stepKey: "department_review" | "finance_review",
) {
  // 申请人补件或前序节点复审完成后，流程会重新回到曾经执行退回的 review 节点。
  // 此时横向进度表达的是“当前有效进度”，不能继续展示历史退回结果；
  // 历史 `Returned` 只保留在纵向审计记录里，当前节点应显示等待重新审批。
  const expectedStatus =
    stepKey === "department_review" ? "pending_department_head" : "pending_finance";
  return (
    detail.ticket.status === expectedStatus
    && detail.ticket.current_node === stepKey
    && detail.action_logs.some(
      (log) => log.node_code === stepKey && log.action.toLowerCase().includes("return"),
    )
  );
}

function readTimelineActorLabelMap(
  workflowContext: ApprovalTicketDetailResponseContract["workflow_context"],
) {
  const rawValue = workflowContext?.timeline_actor_labels;
  if (!rawValue || typeof rawValue !== "object" || Array.isArray(rawValue)) {
    return {} as Record<string, string>;
  }
  return Object.fromEntries(
    Object.entries(rawValue).filter(
      (entry): entry is [string, string] => typeof entry[0] === "string" && typeof entry[1] === "string",
    ),
  );
}

function readNumber(value: unknown) {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function readBoolean(value: unknown) {
  return typeof value === "boolean" ? value : null;
}
