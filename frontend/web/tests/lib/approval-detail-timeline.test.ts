import type { ApprovalTicketDetailResponseContract } from "@keeya/contracts";
import { describe, expect, it } from "vitest";

import { formatIsoDateTime } from "@/lib/approvals-display";
import { buildApprovalProgressSteps } from "@/lib/approval-detail-timeline";

const TIMELINE_LABELS = {
  timelineActorDepartmentApprover: "Department approver",
  timelineActorFinanceApprover: "Finance approver",
  timelineActorOwnerApprover: "Owner approver",
  timelineDecisionApproved: "Approved",
  timelineDecisionClosed: "Closed",
  timelineDecisionRejected: "Rejected",
  timelineDecisionReturned: "Returned",
  timelineDecisionSubmitted: "Submitted",
  timelineStepDepartmentReview: "Department review",
  timelineStepFinanceReview: "Finance review",
  timelineStepFinished: "Finished",
  timelineStepOwnerReview: "Owner review",
  timelineStepStatusCompleted: "Completed",
  timelineStepStatusCurrent: "Pending",
  timelineStepStatusPending: "Waiting",
  timelineStepSubmitted: "Submitted",
  timelineWaitingApplicantResubmission: "Waiting for applicant resubmission",
  timelineWaitingDepartmentApproval: "Waiting for department approval",
  timelineWaitingDepartmentReApproval: "Waiting for department re-approval",
  timelineWaitingFinanceApproval: "Waiting for finance approval",
  timelineWaitingFinanceReApproval: "Waiting for finance re-approval",
  timelineWaitingOwnerApproval: "Waiting for owner approval",
} as const;

function createApprovalDetail(
  overrides: Partial<ApprovalTicketDetailResponseContract> = {},
): ApprovalTicketDetailResponseContract {
  return {
    ticket: {
      id: "approval_001",
      company_id: "company_001",
      ticket_type: "expense",
      source_doc_id: "source_001",
      status: "draft",
      current_node: "applicant_draft",
      applicant_id: "user_001",
      amount_minor: 42000,
      currency: "EUR",
      source_channel: "desktop",
      ticket_version: 1,
    },
    action_logs: [],
    rule_hits: [],
    workflow_context: {
      applicant_label: "Alice Applicant",
      timeline_actor_labels: {
        submitted: "Alice Applicant",
      },
      updated_at: "2026-04-24T00:59:00.000Z",
    },
    ...overrides,
  };
}

describe("approval detail timeline", () => {
  it("keeps the current unhandled draft step pending instead of fabricating a processed time", () => {
    // 中文注释：这个用例直接守护用户截图里的问题。
    // draft/applicant_draft 只有 workflow_context.updated_at，并不代表“Submitted 节点已处理”；
    // 当前节点应该继续显示待处理语义，而不是偷用更新时间冒充处理时间。
    const detail = createApprovalDetail();

    const steps = buildApprovalProgressSteps({
      detail,
      locale: "en-US",
      t: (key) => TIMELINE_LABELS[key],
      applicantLabel: "Alice Applicant",
    });

    expect(steps[0]).toMatchObject({
      actor: "Alice Applicant",
      decision: null,
      key: "submitted",
      meta: null,
      srStatus: "Pending",
      status: "current",
    });
    expect(steps[0]?.meta).not.toBe(
      formatIsoDateTime(String(detail.workflow_context?.updated_at), "en-US"),
    );
  });

  it("marks downstream steps as waiting until the previous node is processed", () => {
    // 中文注释：未来 review 节点还没发生真实审批动作时，不应该提前出现“Department approver / Finance approver”
    // 这类占位审批人，否则用户会误以为系统已经知道是谁审批，和产品要求的“审批后才有审批人员”相冲突。
    const detail = createApprovalDetail();

    const steps = buildApprovalProgressSteps({
      detail,
      locale: "en-US",
      t: (key) => TIMELINE_LABELS[key],
      applicantLabel: "Alice Applicant",
    });

    expect(steps[1]).toMatchObject({
      actor: null,
      decision: null,
      key: "department_review",
      meta: null,
      srStatus: "Waiting",
      status: "pending",
    });
    expect(steps[2]).toMatchObject({
      actor: null,
      decision: null,
      key: "finance_review",
      meta: null,
      srStatus: "Waiting",
      status: "pending",
    });
  });

  it("does not fabricate a current approver label before the current review step is actually handled", () => {
    // 中文注释：当前节点即使已经轮到某个 review step，只要后端还没有给出真实 actor，
    // 前端也不能用泛化角色文案冒充“审批人员”；否则详情页会把“待审批”误画成“已有审批人”。
    const baseDetail = createApprovalDetail();
    const detail = createApprovalDetail({
      ticket: {
        ...baseDetail.ticket,
        status: "pending_finance",
        current_node: "finance_review",
      },
      workflow_context: {
        ...baseDetail.workflow_context,
        timeline_actor_labels: {
          submitted: "Alice Applicant",
        },
      },
    });

    const steps = buildApprovalProgressSteps({
      detail,
      locale: "en-US",
      t: (key) => TIMELINE_LABELS[key],
      applicantLabel: "Alice Applicant",
    });

    expect(steps[2]).toMatchObject({
      actor: null,
      decision: "Waiting for finance approval",
      key: "finance_review",
      meta: null,
      srStatus: "Pending",
      status: "current",
    });
  });

  it("keeps completed steps on action log time instead of the generic status label", () => {
    // 中文注释：一旦某个节点真的被处理过，时间线应该优先展示后端 action log 的 acted_at，
    // 这样页面才能满足 PRD 里的审计追溯要求，而不是只剩一个模糊的 Completed 标签。
    const detail = createApprovalDetail({
      ticket: {
        ...createApprovalDetail().ticket,
        status: "pending_finance",
        current_node: "finance_review",
      },
      action_logs: [
        {
          id: "log_submit",
          company_id: "company_001",
          ticket_id: "approval_001",
          node_code: "finance_review",
          approver_id: "user_001",
          action: "approval.submit",
          comment: null,
          acted_at: "2026-04-24T00:59:00.000Z",
        },
      ],
      workflow_context: {
        applicant_label: "Alice Applicant",
        timeline_actor_labels: {
          submitted: "Alice Applicant",
        },
        updated_at: "2026-04-24T00:59:00.000Z",
      },
    });

    const steps = buildApprovalProgressSteps({
      detail,
      locale: "en-US",
      t: (key) => TIMELINE_LABELS[key],
      applicantLabel: "Alice Applicant",
    });

    expect(steps[0]).toMatchObject({
      actor: "Alice Applicant",
      decision: "Submitted",
      key: "submitted",
      status: "completed",
      meta: formatIsoDateTime("2026-04-24T00:59:00.000Z", "en-US"),
      srStatus: "Completed",
    });
  });

  it("shows resolved actor labels only on completed review steps", () => {
    // 中文注释：时间线里的审批人员必须对应“已经发生的审批动作”。
    // 所以 finance_review 完成后要显示 Fiona Finance，而当前 owner_review 还没处理时必须保持空值。
    const detail = createApprovalDetail({
      ticket: {
        ...createApprovalDetail().ticket,
        status: "pending_owner",
        current_node: "owner_review",
      },
      action_logs: [
        {
          id: "log_finance",
          company_id: "company_001",
          ticket_id: "approval_001",
          node_code: "finance_review",
          approver_id: "user_finance_1",
          action: "approval.approve",
          comment: null,
          acted_at: "2026-04-24T01:20:00.000Z",
        },
      ],
      workflow_context: {
        applicant_label: "Alice Applicant",
        timeline_actor_labels: {
          submitted: "Alice Applicant",
          finance_review: "Fiona Finance",
        },
        updated_at: "2026-04-24T01:20:00.000Z",
      },
    });

    const steps = buildApprovalProgressSteps({
      detail,
      locale: "en-US",
      t: (key) => TIMELINE_LABELS[key],
      applicantLabel: "Alice Applicant",
    });

    expect(steps[2]).toMatchObject({
      actor: "Fiona Finance",
      decision: "Approved",
      key: "finance_review",
      status: "completed",
    });
    expect(steps[3]).toMatchObject({
      actor: null,
      decision: "Waiting for owner approval",
      key: "owner_review",
      status: "current",
    });
  });

  it("truncates process progress to applicant when a later node returns the ticket to applicant", () => {
    const detail = createApprovalDetail({
      ticket: {
        ...createApprovalDetail().ticket,
        status: "pending_supplemental",
        current_node: "applicant_supplement",
      },
      action_logs: [
        {
          id: "log_department_return",
          company_id: "company_001",
          ticket_id: "approval_001",
          node_code: "department_review",
          approver_id: "user_department_1",
          action: "approval.return",
          comment: "Need receipt",
          acted_at: "2026-04-24T01:10:00.000Z",
        },
        {
          id: "log_finance_reject",
          company_id: "company_001",
          ticket_id: "approval_001",
          node_code: "finance_review",
          approver_id: "user_finance_1",
          action: "approval.reject",
          comment: "Policy mismatch",
          acted_at: "2026-04-24T01:20:00.000Z",
        },
      ],
      workflow_context: {
        applicant_label: "Alice Applicant",
        timeline_actor_labels: {
          department_review: "Dora Department",
          finance_review: "Fiona Finance",
          submitted: "Alice Applicant",
        },
      },
    });

    const steps = buildApprovalProgressSteps({
      detail,
      locale: "en-US",
      t: (key) => TIMELINE_LABELS[key],
      applicantLabel: "Alice Applicant",
    });

    expect(steps).toHaveLength(1);
    expect(steps[0]).toMatchObject({
      actor: "Alice Applicant",
      decision: "Waiting for applicant resubmission",
      key: "submitted",
      status: "current",
    });
  });

  it("truncates process progress to department review after finance returns for department re-approval", () => {
    const detail = createApprovalDetail({
      ticket: {
        ...createApprovalDetail().ticket,
        status: "pending_department_head",
        current_node: "department_review",
      },
      action_logs: [
        {
          id: "log_department_approve",
          company_id: "company_001",
          ticket_id: "approval_001",
          node_code: "department_review",
          approver_id: "user_department_1",
          action: "approval.approve",
          comment: "Business need confirmed",
          acted_at: "2026-04-24T01:10:00.000Z",
        },
        {
          id: "log_finance_return",
          company_id: "company_001",
          ticket_id: "approval_001",
          node_code: "finance_review",
          approver_id: "user_finance_1",
          action: "approval.return",
          comment: "Department should re-check",
          acted_at: "2026-04-24T01:20:00.000Z",
        },
      ],
      workflow_context: {
        applicant_label: "Alice Applicant",
        return_target_node: "department_review",
        timeline_actor_labels: {
          department_review: "Dora Department",
          finance_review: "Fiona Finance",
          submitted: "Alice Applicant",
        },
      },
    });

    const steps = buildApprovalProgressSteps({
      detail,
      locale: "en-US",
      t: (key) => TIMELINE_LABELS[key],
      applicantLabel: "Alice Applicant",
    });

    expect(steps).toHaveLength(2);
    expect(steps[1]).toMatchObject({
      actor: null,
      decision: "Waiting for department re-approval",
      key: "department_review",
      status: "current",
    });
  });

  it("shows finance re-approval waiting after applicant resubmits from a finance return", () => {
    // 中文注释：横向 Process progress 表达当前有效节点，不能把旧 finance return 当成当前财务节点结果。
    // 完整的 Returned / Resubmitted 历史仍保留在纵向 Audit trail，这里只守护当前节点文案。
    const detail = createApprovalDetail({
      ticket: {
        ...createApprovalDetail().ticket,
        status: "pending_finance",
        current_node: "finance_review",
      },
      action_logs: [
        {
          id: "log_department_approve",
          company_id: "company_001",
          ticket_id: "approval_001",
          node_code: "department_review",
          approver_id: "user_department_1",
          action: "approval.approve",
          comment: "Business need confirmed",
          acted_at: "2026-04-24T01:10:00.000Z",
        },
        {
          id: "log_finance_return",
          company_id: "company_001",
          ticket_id: "approval_001",
          node_code: "finance_review",
          approver_id: "user_finance_1",
          action: "approval.return",
          comment: "Need applicant correction",
          acted_at: "2026-04-24T01:20:00.000Z",
        },
        {
          id: "log_applicant_resubmit",
          company_id: "company_001",
          ticket_id: "approval_001",
          node_code: "applicant_supplement",
          approver_id: "user_001",
          action: "expense.supplement",
          comment: "Supplemental materials submitted",
          acted_at: "2026-04-24T01:35:00.000Z",
        },
      ],
      workflow_context: {
        applicant_label: "Alice Applicant",
        timeline_actor_labels: {
          department_review: "Dora Department",
          finance_review: "Fiona Finance",
          submitted: "Alice Applicant",
        },
      },
    });

    const steps = buildApprovalProgressSteps({
      detail,
      locale: "en-US",
      t: (key) => TIMELINE_LABELS[key],
      applicantLabel: "Alice Applicant",
    });

    expect(steps[2]).toMatchObject({
      actor: null,
      decision: "Waiting for finance re-approval",
      key: "finance_review",
      meta: null,
      status: "current",
    });
  });
});
