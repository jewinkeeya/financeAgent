import type { ApprovalTicketDetailResponseContract } from "@keeya/contracts";

import {
  type ApprovalProgressStep,
  type ApprovalProgressStepStatus,
  buildApprovalProgressSteps,
} from "@/lib/approval-detail-timeline";
import { formatApprovalLabel, formatIsoDateTime } from "@/lib/approvals-display";

const DETAIL_CARD_CLASS_NAME =
  "rounded-[8px] border border-white/90 bg-white/[0.94] p-5 shadow-[0_16px_36px_rgba(56,86,151,0.09)]";

type ApprovalTimelineTranslator = (key: string, values?: Record<string, string | number>) => string;

export function renderApprovalProcessProgressSection({
  applicantLabel,
  detail,
  locale,
  t,
}: {
  applicantLabel: string;
  detail: ApprovalTicketDetailResponseContract;
  locale: string;
  t: ApprovalTimelineTranslator;
}) {
  const steps = buildApprovalProgressSteps({ applicantLabel, detail, locale, t });
  return (
    <section className={DETAIL_CARD_CLASS_NAME}>
      <h2 className="text-base font-extrabold text-[color:var(--ink)]">{t("processProgress")}</h2>
      {steps.length ? (
        <div className="mt-5 overflow-x-auto pb-1">
          <ol
            className="timeline-progress-track grid w-full"
            style={{
              gridTemplateColumns:
                steps.length === 1 ? "minmax(180px,260px)" : `repeat(${steps.length}, minmax(0, 1fr))`,
              justifyContent: steps.length === 1 ? "start" : undefined,
            }}
          >
            {steps.map((step, index) => renderApprovalProgressStep(step, index, steps.length))}
          </ol>
        </div>
      ) : (
        <p className="mt-4 text-sm font-bold text-[color:var(--muted)]">{t("noActionLogs")}</p>
      )}
    </section>
  );
}

export function renderApprovalAuditTrailSection({
  applicantLabel,
  detail,
  locale,
  t,
}: {
  applicantLabel: string;
  detail: ApprovalTicketDetailResponseContract;
  locale: string;
  t: ApprovalTimelineTranslator;
}) {
  const items = buildApprovalAuditTrailItems({ applicantLabel, detail, locale, t });
  return (
    <section className={DETAIL_CARD_CLASS_NAME}>
      <h2 className="text-base font-extrabold text-[color:var(--ink)]">{t("auditTrail")}</h2>
      {items.length ? (
        <ol className="mt-5">
          {items.map((item, index) => (
            <li
              className="relative grid grid-cols-[32px_minmax(0,1fr)_auto] gap-3 pb-4 last:pb-0"
              key={item.key}
            >
              {index < items.length - 1 ? (
                <span
                  aria-hidden="true"
                  className="absolute left-[11px] top-7 h-[calc(100%-18px)] w-1 rounded-full bg-[#dfe5f2]"
                />
              ) : null}
              <span className={`relative z-10 mt-1 h-6 w-6 rounded-full ${item.dotClassName}`} />
              <div className="min-w-0">
                <p className="text-xs font-bold text-[color:var(--muted)]">{item.meta}</p>
                <p className="mt-1 break-words text-sm font-extrabold text-[color:var(--ink)]">
                  {item.title}
                </p>
                <p className="mt-1 break-words text-sm font-semibold leading-6 text-[color:var(--muted)]">
                  {item.description}
                </p>
                {item.returnTarget ? (
                  <p className="mt-1 text-xs font-bold text-[color:var(--accent)]">
                    {t("auditReturnedTo", { target: item.returnTarget })}
                  </p>
                ) : null}
              </div>
              <span className={`h-fit rounded-full px-4 py-1.5 text-xs font-extrabold ${item.badgeClassName}`}>
                {item.badge}
              </span>
            </li>
          ))}
        </ol>
      ) : (
        <p className="mt-4 text-sm font-bold text-[color:var(--muted)]">{t("noActionLogs")}</p>
      )}
    </section>
  );
}

function renderApprovalProgressStep(step: ApprovalProgressStep, index: number, stepCount: number) {
  const isSingleStep = stepCount === 1;
  const isLast = index === stepCount - 1;
  return (
    <li
      aria-current={step.status === "current" ? "step" : undefined}
      className={`relative min-w-0 px-2 ${isSingleStep ? "text-left" : "text-center"}`}
      key={step.key}
    >
      {!isLast ? (
        <span
          aria-hidden="true"
          className={`timeline-progress-line absolute left-1/2 right-[-50%] top-[15px] h-0.5 ${getApprovalProgressLineClassName(step.status)}`}
        />
      ) : null}
      <div className={`relative z-10 flex min-w-0 flex-col ${isSingleStep ? "items-start" : "items-center"}`}>
        <span className={`h-8 w-8 rounded-full border-4 ${getApprovalProgressDotClassName(step.status)}`} />
        <p className="mt-3 w-full break-words text-sm font-extrabold text-[color:var(--ink)]">
          {step.label}
        </p>
        {step.actor ? (
          <p className="mt-1 w-full break-words text-xs font-semibold leading-5 text-[color:var(--ink)]">
            {step.actor}
          </p>
        ) : null}
        {step.decision ? (
          <p className="mt-1 w-full break-words text-xs font-extrabold leading-5 text-[color:var(--accent)]">
            {step.decision}
          </p>
        ) : null}
        {step.meta ? (
          <p className="mt-1 w-full break-words text-xs font-semibold leading-5 text-[color:var(--muted)]">
            {step.meta}
          </p>
        ) : null}
        <span className="sr-only">{step.srStatus}</span>
      </div>
    </li>
  );
}

function buildApprovalAuditTrailItems({
  applicantLabel,
  detail,
  locale,
  t,
}: {
  applicantLabel: string;
  detail: ApprovalTicketDetailResponseContract;
  locale: string;
  t: ApprovalTimelineTranslator;
}) {
  const actorLabelsByStep = readTimelineActorLabelMap(detail.workflow_context);
  const latestReturnLogId = findLatestReturnLogId(detail);
  let version = 1;
  let round = 1;

  return detail.action_logs.map((log, index) => {
    if (isSupplementAction(log.action) && index > 0) {
      version += 1;
      round += 1;
    }
    const closedTerminalDisplay = buildClosedTerminalAuditDisplay({
      actorLabelsByStep,
      applicantLabel,
      detail,
      log,
      t,
    });
    const actionTone = closedTerminalDisplay?.tone ?? getAuditActionTone(log.action);
    const nodeLabel = closedTerminalDisplay?.nodeLabel ?? getAuditNodeLabel(log.node_code, t);
    const actorLabel =
      closedTerminalDisplay?.actorLabel ?? resolveAuditActorLabel({ actorLabelsByStep, applicantLabel, log });
    const actionLabel = closedTerminalDisplay?.actionLabel ?? getAuditActionLabel(log.action, t);
    const badgeLabel = closedTerminalDisplay?.badgeLabel ?? getAuditBadgeLabel(log.action, t);
    return {
      badge: badgeLabel,
      badgeClassName: getAuditBadgeClassName(actionTone),
      description: log.comment?.trim() || t("auditNoComment"),
      dotClassName: getAuditDotClassName(actionTone),
      key: log.id,
      meta: `${formatIsoDateTime(log.acted_at, locale)} · ${t("auditRoundVersion", { round, version })}`,
      returnTarget: resolveAuditReturnTarget({ detail, isLatestReturn: log.id === latestReturnLogId, log, t }),
      title: t("auditEntryTitle", {
        action: actionLabel,
        actor: actorLabel,
        node: nodeLabel,
      }),
    };
  });
}

function resolveAuditActorLabel({
  actorLabelsByStep,
  applicantLabel,
  log,
}: {
  actorLabelsByStep: Record<string, string>;
  applicantLabel: string;
  log: ApprovalTicketDetailResponseContract["action_logs"][number];
}) {
  const stepKey = getAuditStepKeyForLog(log);
  return actorLabelsByStep[stepKey] ?? log.approver_id ?? applicantLabel;
}

function resolveAuditReturnTarget({
  detail,
  isLatestReturn,
  log,
  t,
}: {
  detail: ApprovalTicketDetailResponseContract;
  isLatestReturn: boolean;
  log: ApprovalTicketDetailResponseContract["action_logs"][number];
  t: ApprovalTimelineTranslator;
}) {
  if (!isReturnAction(log.action)) {
    return null;
  }
  if (isLatestReturn && readWorkflowString(detail.workflow_context, "return_target_node") === "department_review") {
    return t("returnTargetDepartmentReview");
  }
  if (
    isLatestReturn
    && detail.ticket.status === "pending_department_head"
    && detail.ticket.current_node === "department_review"
  ) {
    return t("returnTargetDepartmentReview");
  }
  return t("returnTargetApplicant");
}

function findLatestReturnLogId(detail: ApprovalTicketDetailResponseContract) {
  return [...detail.action_logs].reverse().find((log) => isReturnAction(log.action))?.id ?? null;
}

function buildClosedTerminalAuditDisplay({
  actorLabelsByStep,
  applicantLabel,
  detail,
  log,
  t,
}: {
  actorLabelsByStep: Record<string, string>;
  applicantLabel: string;
  detail: ApprovalTicketDetailResponseContract;
  log: ApprovalTicketDetailResponseContract["action_logs"][number];
  t: ApprovalTimelineTranslator;
}) {
  if (detail.ticket.status !== "closed") {
    return null;
  }
  const decisionLog = findLastApprovalDecisionLog(detail);
  if (!decisionLog) {
    return null;
  }
  const closeLog = findLastCloseActionLog(detail);
  if ((closeLog && log.id !== closeLog.id) || (!closeLog && log.id !== decisionLog.id)) {
    return null;
  }
  const decisionLabel = getClosedTerminalDecisionText(decisionLog.action, t);
  if (!decisionLabel) {
    return null;
  }
  const decisionStepKey = getAuditStepKeyForLog(decisionLog);
  const closedDecisionLabel = `${decisionLabel} & ${t("timelineDecisionClosed").toLowerCase()}`;
  // 关闭日志在审计视图里仍然占一行，但它表达的是最终业务结论已经归档。
  // 若后端已经自动关闭且没有 close 日志，则把最后一次 approve/reject 决策直接展示为 Finished。
  // 展示责任人和颜色都跟随最后一次业务决策，而不是跟随执行 close 的财务人员。
  return {
    actionLabel: closedDecisionLabel,
    actorLabel: actorLabelsByStep[decisionStepKey] ?? decisionLog.approver_id ?? applicantLabel,
    badgeLabel: closedDecisionLabel,
    nodeLabel: t("timelineStepFinished"),
    tone: getAuditActionTone(decisionLog.action),
  };
}

function getClosedTerminalDecisionText(action: string, t: ApprovalTimelineTranslator) {
  const normalizedAction = action.toLowerCase();
  if (normalizedAction.includes("reject")) {
    return t("reject");
  }
  if (normalizedAction.includes("approve")) {
    return t("timelineDecisionApproved");
  }
  return null;
}

function findLastApprovalDecisionLog(detail: ApprovalTicketDetailResponseContract) {
  return [...detail.action_logs].reverse().find((log) => {
    const normalizedAction = log.action.toLowerCase();
    return normalizedAction.includes("approve") || normalizedAction.includes("reject");
  }) ?? null;
}

function findLastCloseActionLog(detail: ApprovalTicketDetailResponseContract) {
  return [...detail.action_logs].reverse().find((log) => isCloseAction(log.action)) ?? null;
}

function getAuditActionLabel(action: string, t: ApprovalTimelineTranslator) {
  const normalizedAction = action.toLowerCase();
  if (normalizedAction.includes("submit")) {
    return t("auditActionSubmitted");
  }
  if (normalizedAction.includes("supplement")) {
    return t("auditActionSupplemented");
  }
  if (normalizedAction.includes("return") || normalizedAction.includes("request_more_info")) {
    return t("auditActionReturned");
  }
  if (normalizedAction.includes("reject")) {
    return t("auditActionRejected");
  }
  if (normalizedAction.includes("close")) {
    return t("auditActionClosed");
  }
  if (normalizedAction.includes("approve")) {
    return t("auditActionApproved");
  }
  return formatApprovalLabel(action);
}

function getAuditBadgeLabel(action: string, t: ApprovalTimelineTranslator) {
  const normalizedAction = action.toLowerCase();
  if (normalizedAction.includes("return") || normalizedAction.includes("request_more_info")) {
    return t("timelineDecisionReturned");
  }
  if (normalizedAction.includes("reject")) {
    return t("timelineDecisionRejected");
  }
  if (normalizedAction.includes("approve")) {
    return t("timelineDecisionApproved");
  }
  if (normalizedAction.includes("supplement")) {
    return t("auditBadgeResubmitted");
  }
  if (normalizedAction.includes("close")) {
    return t("timelineDecisionClosed");
  }
  return t("timelineDecisionSubmitted");
}

function getAuditNodeLabel(nodeCode: string, t: ApprovalTimelineTranslator) {
  if (nodeCode === "department_review") {
    return t("timelineStepDepartmentReview");
  }
  if (nodeCode === "finance_review") {
    return t("timelineStepFinanceReview");
  }
  if (nodeCode === "owner_review") {
    return t("timelineStepOwnerReview");
  }
  if (nodeCode === "applicant_supplement") {
    return t("returnTargetApplicant");
  }
  if (nodeCode === "approval_completed" || nodeCode === "closed" || nodeCode === "archived") {
    return t("timelineStepFinished");
  }
  return t("timelineStepSubmitted");
}

function getAuditStepKeyForLog(log: ApprovalTicketDetailResponseContract["action_logs"][number]) {
  const normalizedAction = log.action.toLowerCase();
  if (
    normalizedAction.includes("close")
    || ["approval_completed", "closed", "archived"].includes(log.node_code)
  ) {
    // 归档/完成类日志的责任人来自 finished 节点，而不是申请人提交节点。
    // 否则外部服务购买完成后会显示成“申请人 Closed at Submitted”，和真实审计动作人不符。
    return "finished";
  }
  if (normalizedAction.includes("submit") || normalizedAction.includes("supplement")) {
    return "submitted";
  }
  if (["department_review", "finance_review", "owner_review"].includes(log.node_code)) {
    return log.node_code;
  }
  return "submitted";
}

function getAuditActionTone(action: string) {
  const normalizedAction = action.toLowerCase();
  if (normalizedAction.includes("return") || normalizedAction.includes("request_more_info")) {
    return "warning";
  }
  if (normalizedAction.includes("reject")) {
    return "destructive";
  }
  if (normalizedAction.includes("approve") || normalizedAction.includes("submit") || normalizedAction.includes("supplement")) {
    return "success";
  }
  return "default";
}

function getAuditDotClassName(tone: string) {
  if (tone === "success") {
    return "bg-emerald-500";
  }
  if (tone === "warning") {
    return "bg-amber-500";
  }
  if (tone === "destructive") {
    return "bg-rose-500";
  }
  return "bg-slate-500";
}

function getAuditBadgeClassName(tone: string) {
  if (tone === "success") {
    return "bg-emerald-50 text-emerald-700";
  }
  if (tone === "warning") {
    return "bg-amber-50 text-amber-700";
  }
  if (tone === "destructive") {
    return "bg-rose-50 text-rose-700";
  }
  return "bg-slate-100 text-slate-700";
}

function isSupplementAction(action: string) {
  return action.toLowerCase().includes("supplement");
}

function isReturnAction(action: string) {
  const normalizedAction = action.toLowerCase();
  return normalizedAction.includes("return") || normalizedAction.includes("request_more_info");
}

function isCloseAction(action: string) {
  return action.toLowerCase().includes("close");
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

function readWorkflowString(
  workflowContext: ApprovalTicketDetailResponseContract["workflow_context"],
  key: string,
) {
  const value = workflowContext?.[key];
  return typeof value === "string" && value.trim() ? value : null;
}

function getApprovalProgressDotClassName(status: ApprovalProgressStepStatus) {
  if (status === "completed" || status === "terminal") {
    return "border-[color:var(--accent)] bg-[color:var(--accent)]";
  }
  if (status === "current") {
    return "border-[color:var(--accent)] bg-white shadow-[0_0_0_5px_rgba(47,124,246,0.10)]";
  }
  return "border-[#dfe5f2] bg-white";
}

function getApprovalProgressLineClassName(status: ApprovalProgressStepStatus) {
  return status === "completed" || status === "terminal"
    ? "bg-[color:var(--accent)]"
    : "bg-[#dfe5f2]";
}
