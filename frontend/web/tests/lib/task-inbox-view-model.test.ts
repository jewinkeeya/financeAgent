import { describe, expect, it } from "vitest";

import {
  buildDesktopInboxDetail,
  buildPendingInboxRows,
  buildPendingQueueSections,
  buildPendingSummaryCards,
  buildTeamsInboxSections,
  buildTaskInboxHref,
  buildTeamsInboxDetail,
  buildTeamsInboxRows,
  getTaskInboxStatusKey,
} from "../../src/lib/task-inbox-view-model";
import { invoiceCheckerReasonMessagesEn } from "../../src/i18n/messages/invoice-checker-reason";
import type { TaskInboxItem } from "../../src/lib/task-inbox-types";

function item(overrides: Partial<TaskInboxItem> = {}): TaskInboxItem {
  return {
    action_expires_at: null,
    action_round: "1:1",
    action_state: "actionable",
    action_token: "token-1",
    business_context: null,
    business_ref_id: "source-1",
    business_ref_type: "source_file",
    business_title: null,
    blocker_surface: null,
    deeplink_url: "/teams/tasks/notif-1",
    deadline_at: "2030-04-16T12:00:00Z",
    display_summary: "Confirm the uploaded receipt.",
    is_latest_message: true,
    item_id: "notif-1",
    item_ref_type: "notification",
    job_id: "job-1",
    job_state: "requires_user_action",
    job_type: "invoice_ocr",
    job_version: 1,
    latest_deeplink_url: "/teams/tasks/notif-1",
    latest_job_id: "job-1",
    latest_message: "OCR needs confirmation",
    latest_notification_id: "notif-1",
    message_status: "current",
    message_version: 1,
    next_action: "confirm_fields",
    ocr_candidate: null,
    reason_code: null,
    reason_message: null,
    recommended_action: null,
    requested_message_version: 1,
    required_actor_ref: "user_employee_1",
    required_actor_role: "employee",
    source_file_id: null,
    stale_reason: null,
    submitted_at: null,
    submitter_label: null,
    verification_status: "WARN",
    work_item_id: "wi-1",
    work_item_state: "inbox",
    ...overrides,
  };
}

describe("task inbox view model", () => {
  it("uses backend action_state and latest_deeplink_url for stale tasks", () => {
    const stale = item({
      action_state: "open_latest",
      action_token: null,
      deeplink_url: "/teams/tasks/old",
      item_id: "old",
      latest_deeplink_url: "/teams/tasks/new",
      stale_reason: "stale_message",
    });

    expect(getTaskInboxStatusKey(stale)).toBe("status.openLatest");
    expect(buildTaskInboxHref(stale, "teams")).toBe("/teams/tasks/new");
  });

  it("normalizes legacy desktop and teams deeplinks into current task detail routes", () => {
    const legacy = item({
      deeplink_url: "/tasks/job-legacy?message_version=3",
      latest_deeplink_url: "/tasks/job-legacy?message_version=3",
      message_version: 3,
    });

    expect(buildTaskInboxHref(legacy, "desktop")).toBe("/app/tasks/job-legacy?ref_type=job&message_version=3");
    expect(buildTaskInboxHref(legacy, "teams")).toBe("/teams/tasks/job-legacy?ref_type=job&message_version=3");
  });

  it("builds Pending rows from backend fields without local task-state inference", () => {
    const rows = buildPendingInboxRows([item()], (value) => `due:${value}`);

    expect(rows).toEqual([
      {
        actionLabelKey: "open",
        assigneeLabel: "employee",
        badgeTone: "warning",
        description: "Confirm the uploaded receipt.",
        href: "/teams/tasks/notif-1",
        id: "notif-1",
        objectLabel: "source-1",
        objectTypeLabel: "source file",
        priorityKey: "priority.high",
        statusKey: "status.actionable",
        typeLabel: "confirm fields",
      },
    ]);
  });

  it("excludes non-actionable tasks from Pending rows", () => {
    const rows = buildPendingInboxRows(
      [
        item(),
        item({
          action_state: "readonly",
          action_token: null,
          display_summary: "invoice OCR confirmation completed",
          job_id: "job-completed",
          job_state: "succeeded",
          item_id: "notif-completed",
          next_action: null,
          ocr_candidate: {
            confirmation_status: "confirmed",
            confirmed_fields_present: true,
            fields: [
              {
                key: "supplier_name",
                label: "Supplier",
                source: "normalized_value",
                value: "WeWork India Management Private Limited",
              },
            ],
            reason_codes: [],
            source: "normalized_value",
          },
        }),
        item({
          action_state: "expired",
          action_token: null,
          item_id: "notif-expired",
          job_id: "job-expired",
        }),
        item({
          action_state: "open_latest",
          action_token: null,
          item_id: "notif-stale",
          job_id: "job-stale",
          stale_reason: "stale_message",
        }),
      ],
      (value) => `due:${value}`,
    );

    expect(rows.map((row) => row.id)).toEqual(["notif-1"]);
  });

  it("excludes approval tickets from Pending rows because Approvals owns that branch", () => {
    const rows = buildPendingInboxRows(
      [
        item({
          business_context: "Team lunch reimbursement",
          business_ref_id: "approval_pending_finance_1",
          business_ref_type: "approval_ticket",
          business_title: "ACME SAS",
          display_summary: "ACME SAS is waiting for finance review",
          item_id: "approval-1",
          job_type: "approval",
          latest_message: "ACME SAS is waiting for finance review",
          next_action: null,
          required_actor_role: "finance",
          submitted_at: "2030-04-16T12:00:00Z",
          submitter_label: "employee@example.com",
        }),
      ],
      (value) => `due:${value}`,
    );

    expect(rows).toEqual([]);
  });

  it("excludes customer collection approval projection from Pending rows", () => {
    // AI 编辑注释：回款审批单现在同样由 Approvals read model 承接。
    // Pending 只展示非审批任务 runtime 待办，避免把审批单状态、回款状态和任务状态混在一个列表里。
    const rows = buildPendingInboxRows(
      [
        item({
          business_context: "April customer collection evidence for invoice INV-2026-07",
          business_ref_id: "approval_collection_1",
          business_ref_type: "approval_ticket",
          business_title: "Acme Retail",
          display_summary: "Acme Retail customer collection approval needs finance review",
          item_id: "collection-approval-1",
          job_type: "approval",
          latest_message: "Acme Retail customer collection approval needs finance review",
          next_action: null,
          required_actor_role: "finance",
          submitter_label: "sales@example.com",
        }),
      ],
      (value) => `due:${value}`,
    );

    expect(rows).toEqual([]);
  });

  it("excludes approval tickets even when the backend summary looks actionable", () => {
    const rows = buildPendingInboxRows(
      [
        item({
          business_context: null,
          business_ref_id: "approval_pending_finance_2",
          business_ref_type: "approval_ticket",
          display_summary: "approval_pending_finance_2 is waiting for finance review",
          item_id: "approval-2",
          job_type: "approval",
          latest_message: "approval_pending_finance_2 is waiting for finance review",
          next_action: null,
          required_actor_role: "finance",
          submitter_label: "employee@example.com",
        }),
      ],
      (value) => `due:${value}`,
    );

    expect(rows).toEqual([]);
  });

  it("builds one Pending section for all non-approval rows", () => {
    const rows = buildPendingInboxRows(
      [
        item({
          display_summary: "Confirm the uploaded receipt.",
          item_id: "ocr-1",
          job_type: "invoice_ocr",
          next_action: "confirm_fields",
          required_actor_role: "employee",
        }),
      ],
      (value) => `due:${value}`,
    );

    expect(buildPendingQueueSections(rows, "finance")).toEqual([
      { descriptionKey: "sections.all.description", id: "all", rows, titleKey: "sections.all.title" },
    ]);
    expect(buildPendingQueueSections(rows, "employee")).toEqual([
      { descriptionKey: "sections.all.description", id: "all", rows, titleKey: "sections.all.title" },
    ]);
  });

  it("does not build approval-aware summary cards inside Pending", () => {
    const rows = buildPendingInboxRows(
      [
        item({
          deadline_at: "2030-04-16T18:00:00Z",
          display_summary: "Confirm the uploaded receipt.",
          item_id: "ocr-1",
          job_type: "invoice_ocr",
          next_action: "confirm_fields",
          required_actor_role: "employee",
        }),
      ],
      (value) => `due:${value}`,
    );

    expect(buildPendingSummaryCards(rows, "finance", new Date("2030-04-16T12:00:00Z"))).toEqual([]);
    expect(buildPendingSummaryCards(rows, "employee", new Date("2030-04-16T12:00:00Z"))).toEqual([]);
  });

  it("renders blocker surface and recommended action when the backend provides them", () => {
    const rows = buildPendingInboxRows(
      [
        item({
          blocker_surface: "verifier",
          recommended_action: "contact_admin",
          reason_code: "verifier_gate_blocked",
        }),
      ],
      (value) => `due:${value}`,
    );

    expect(rows[0]?.description).toContain("blocker: verifier");
    expect(rows[0]?.description).toContain("action: contact admin");
    expect(rows[0]?.description).toContain("reason: verifier_gate_blocked");
  });

  it("renders invoice checker reason copy without leaking raw reason codes in Pending rows", () => {
    const rows = buildPendingInboxRows(
      [
        item({
          display_summary: "OCR needs review",
          job_type: "invoice_ocr",
          reason_code: "OCR_CORE_FIELDS_INSUFFICIENT",
          recommended_action: "mark_invalid",
        }),
      ],
      (value) => `due:${value}`,
      "desktop",
      invoiceCheckerReasonMessagesEn,
    );

    expect(rows[0]?.description).toContain("Required voucher fields are missing.");
    expect(rows[0]?.description).toContain("Re-upload the voucher.");
    expect(rows[0]?.description).not.toContain("OCR_CORE_FIELDS_INSUFFICIENT");
    expect(rows[0]?.description).not.toContain("mark invalid");
  });

  it("does not expose internal OCR evidence state codes as Pending reason copy", () => {
    const rows = buildPendingInboxRows(
      [
        item({
          display_summary: "OCR evidence is still processing",
          job_type: "invoice_ocr",
          reason_code: "ocr_evidence_missing_ocr_result",
        }),
      ],
      (value) => `due:${value}`,
      "desktop",
      invoiceCheckerReasonMessagesEn,
    );

    expect(rows[0]?.description).toBe("OCR evidence is still processing");
    expect(rows[0]?.description).not.toContain("ocr_evidence_missing_ocr_result");
    expect(rows[0]?.description).not.toContain("The OCR issue is not recognized yet.");
  });

  it("falls back to the desktop task detail route when the backend does not provide a deeplink", () => {
    const rows = buildPendingInboxRows(
      [
        item({
          deeplink_url: null,
          latest_deeplink_url: null,
        }),
      ],
      (value) => `due:${value}`,
    );

    expect(rows[0]?.href).toBe("/app/tasks/job-1?ref_type=job");
  });

  it("uses the current surface when Pending rows fall back to a generated detail route", () => {
    const rows = buildPendingInboxRows(
      [
        item({
          deeplink_url: null,
          latest_deeplink_url: null,
        }),
      ],
      (value) => `due:${value}`,
      "teams",
    );

    expect(rows[0]?.href).toBe("/teams/tasks/notif-1?ref_type=notification&message_version=1");
  });

  it("builds Teams OCR list and detail states from server-filtered visibility", () => {
    const active = item({
      action_state: "actionable",
      required_actor_role: "employee",
    });
    const handoff = item({
      action_state: "readonly",
      action_token: null,
      deeplink_url: null,
      latest_deeplink_url: null,
      required_actor_role: "finance",
      stale_reason: null,
    });
    const readonly = item({
      action_state: "readonly",
      action_token: null,
      required_actor_role: "employee",
    });
    const superseded = item({
      action_state: "open_latest",
      action_token: null,
      latest_job_id: "job-2",
      stale_reason: "superseded",
    });
    const expired = item({
      action_state: "expired",
      action_token: null,
      stale_reason: "expired",
    });

    const rows = buildTeamsInboxRows(
      [active, handoff, readonly, superseded, expired],
      (value) => `due:${value}`,
    );

    expect(rows.map((row) => row.statusKey)).toEqual([
      "status.ocrActive",
      "status.ocrHandoff",
      "status.ocrReadonly",
      "status.ocrSuperseded",
      "status.ocrExpired",
    ]);
    expect(buildTeamsInboxDetail(handoff, (value) => `due:${value}`)).toMatchObject({
      guidanceKey: "guidance.ocrHandoff",
      statusKey: "status.ocrHandoff",
    });
    expect(buildTeamsInboxDetail(readonly, (value) => `due:${value}`).detailRows).toContainEqual({
      labelKey: "fields.nextAction",
      value: "confirm fields",
    });
  });

  it("groups Teams rows into action, tracking, and completed sections", () => {
    const sections = buildTeamsInboxSections(
      [
        item({
          action_state: "actionable",
          business_ref_id: "expense-001",
          item_id: "teams-actionable",
          job_id: "job-teams-actionable",
        }),
        item({
          action_state: "not_allowed",
          action_token: null,
          business_ref_id: "expense-002",
          item_id: "teams-tracking",
          job_id: "job-teams-tracking",
          required_actor_role: "finance",
        }),
        item({
          action_state: "readonly",
          action_token: null,
          business_ref_id: "expense-003",
          item_id: "teams-completed",
          job_id: "job-teams-completed",
          job_state: "succeeded",
          next_action: null,
        }),
      ],
      (value) => `due:${value}`,
    );

    expect(sections.map((section) => section.id)).toEqual([
      "needsAction",
      "tracking",
      "completed",
    ]);
    expect(sections[0]?.rows.map((row) => row.code)).toEqual(["expense-001"]);
    expect(sections[1]?.rows.map((row) => row.code)).toEqual(["expense-002"]);
    expect(sections[2]?.rows.map((row) => row.code)).toEqual(["expense-003"]);
  });

  it("builds desktop OCR candidate detail from backend projection", () => {
    const detail = buildDesktopInboxDetail(
      item({
        action_state: "actionable",
        action_token: "token-ocr",
        ocr_candidate: {
          confirmation_status: "candidate",
          confirmed_fields_present: false,
          fields: [
            {
              key: "supplier_name",
              label: "Supplier",
              source: "normalized_value",
              value: "WeWork India Management Private Limited",
            },
            {
              key: "amount_ttc",
              label: "Amount TTC",
              source: "normalized_value",
              value: 5416.2,
            },
          ],
          reason_codes: ["LEGAL_ELEMENT_RISK", "TVA_RATE_OUT_OF_RANGE"],
          source: "normalized_value",
        },
        required_actor_role: "finance",
      }),
      (value) => `due:${value}`,
    );

    expect(detail.titleKey).toBe("ocrCandidate.title.candidate");
    expect(detail.actionLabelKey).toBe("confirmFields");
    expect(detail.overviewRows).toContainEqual({
      labelKey: "fields.object",
      value: "source_file - source-1",
    });
    expect(detail.overviewRows).toContainEqual({
      labelKey: "fields.nextAction",
      value: "confirm fields",
    });
    expect(detail.trackingRows).toContainEqual({
      labelKey: "fields.job",
      value: "job-1",
    });
    expect(detail.pendingReason).toBe("Confirm the uploaded receipt.");
    expect(detail.pendingFacts).toContainEqual({
      labelKey: "fields.verification",
      value: "WARN",
    });
    expect(detail.ocrCandidate).toMatchObject({
      confirmationStatusKey: "ocrCandidate.status.candidate",
      fieldStatusKey: "ocrCandidate.fieldStatus.candidate",
      hintKey: "ocrCandidate.hint.candidate",
      reasonCodes: ["LEGAL_ELEMENT_RISK", "TVA_RATE_OUT_OF_RANGE"],
      sourceKey: "ocrCandidate.source.normalizedValue",
    });
    expect(detail.ocrCandidate?.fields).toContainEqual({
      key: "supplier_name",
      label: "Supplier",
      statusKey: "ocrCandidate.fieldStatus.candidate",
      value: "WeWork India Management Private Limited",
    });
    expect(detail.ocrCandidate?.fields).toContainEqual({
      key: "amount_ttc",
      label: "Amount TTC",
      statusKey: "ocrCandidate.fieldStatus.candidate",
      value: "5416.2",
    });
  });

  it("builds desktop OCR confirmed detail without candidate action copy", () => {
    const detail = buildDesktopInboxDetail(
      item({
        action_state: "readonly",
        action_token: null,
        display_summary: "invoice OCR confirmation completed",
        job_state: "succeeded",
        next_action: null,
        ocr_candidate: {
          confirmation_status: "confirmed",
          confirmed_fields_present: true,
          fields: [
            {
              key: "tva_rate",
              label: "Tax rate",
              source: "normalized_value",
              value: 18,
            },
          ],
          reason_codes: ["TVA_RATE_OUT_OF_RANGE"],
          source: "normalized_value",
        },
        required_actor_role: null,
      }),
      (value) => `due:${value}`,
    );

    expect(detail.titleKey).toBe("ocrCandidate.title.confirmed");
    expect(detail.actionLabelKey).toBe("open");
    expect(detail.pendingReason).toBe("invoice OCR confirmation completed");
    expect(detail.ocrCandidate).toMatchObject({
      confirmationStatusKey: "ocrCandidate.status.confirmed",
      fieldStatusKey: "ocrCandidate.fieldStatus.confirmed",
      hintKey: "ocrCandidate.hint.confirmed",
    });
    expect(detail.ocrCandidate?.fields).toContainEqual({
      key: "tva_rate",
      label: "Tax rate",
      statusKey: "ocrCandidate.fieldStatus.confirmed",
      value: "18",
    });
  });
});
