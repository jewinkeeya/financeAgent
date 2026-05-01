import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import { describe, expect, it } from "vitest";

import {
  buildMainChatTaskActionEntry,
  type MainChatTaskActionEntry,
} from "../../../src/lib/main-chat-run-result";
import {
  MainChatTaskActionCard,
  type MainChatTaskActionCopy,
} from "../../../src/components/copilot/main-chat-task-action-card";

const COPY: MainChatTaskActionCopy = {
  actionDirectionLabel: "Next action",
  businessResultNotGenerated: "No business result was generated from this file.",
  dismissLabel: "Later",
  fallbackSummary: "Uploaded finance file",
  fallbackReasonDescription: "The task needs review before finance can rely on the result.",
  fieldLabels: {
    actionFailure: "Action error",
    job: "Task",
    reason: "Reason",
    status: "Status",
    verification: "Verification",
  },
  fallbackActionDescription: "Open the task detail to continue from the latest backend state.",
  markInvalidDescription:
    "This file does not look like a usable formal voucher. Open the task detail to mark it invalid or upload a formal voucher.",
  primaryOpenPending: "Open Pending",
  primaryOpenTask: "Open task detail",
  reasonDescriptions: {
    NON_VOUCHER_DOCUMENT:
      "The file is supporting material, not a formal voucher that can create a finance result.",
    OCR_CORE_FIELDS_INSUFFICIENT:
      "Required voucher fields are missing or too uncertain for downstream processing.",
    verifier_unavailable:
      "The verifier is temporarily unavailable, so the result cannot be trusted yet.",
  },
  statusDescriptions: {
    FAIL: "Verification failed",
    PASS: "Verified",
    WARN: "Verified with warnings",
    cancelled: "Cancelled",
    expired: "Expired",
    failed: "Failed",
    forbidden: "Action unavailable",
    pending: "Pending",
    queued: "Queued",
    requires_user_action: "Needs action",
    running: "Running",
    succeeded: "Completed",
    token_expired: "Action expired",
    validation_error: "Action validation failed",
    version_mismatch: "Newer task version available",
    wrong_actor: "Different owner required",
  },
  title: "Task needs attention",
  actionDescriptions: {
    confirm_fields: "Confirm fields in the task detail before downstream processing.",
    contact_admin: "Contact an administrator to restore the verifier before using the result.",
    correct_classification: "Review the classification task before downstream processing.",
    approve_request: "Open the approval task before deciding.",
    mark_invalid: "Open the task detail to mark the file invalid or attach a formal voucher.",
    resolve_duplicate: "Resolve the duplicate in the task detail.",
    return_for_supplement: "Open the task detail to request supporting materials.",
    review_report_warning: "Review the report warning in the task detail.",
    upload_materials: "Upload supporting materials from the task detail.",
    upload_missing_file: "Upload the missing formal file from the task detail.",
  },
};

function buildEntry(overrides: Partial<MainChatTaskActionEntry> = {}): MainChatTaskActionEntry {
  return {
    actionDescriptionKey: "fallback",
    actionFailureCode: null,
    anchorMessageId: "assistant-1",
    businessResultGenerated: false,
    jobId: "job_ocr_1",
    jobType: "invoice_ocr",
    primaryHref: "/app/tasks/job_ocr_1?ref_type=job",
    primaryKind: "task_detail",
    primaryReasonCode: "OCR_CORE_FIELDS_INSUFFICIENT",
    requiredActionType: "upload_missing_file",
    sourceSummary: "source_file - file_ocr_1",
    taskState: "requires_user_action",
    verificationStatus: "FAIL",
    ...overrides,
  };
}

describe("main chat OCR task action entry", () => {
  it("builds a sanitized current-page action entry from OCR RUN_FINISHED.result", () => {
    const entry = buildMainChatTaskActionEntry(
      {
        action_token: "raw-token-must-not-leak",
        business_ref_id: "file_ocr_1",
        business_ref_type: "source_file",
        job_id: "job_ocr_1",
        job_type: "invoice_ocr",
        preview: {
          business_result_generated: false,
          primary_reason_code: "OCR_CORE_FIELDS_INSUFFICIENT",
          required_action_type: "upload_missing_file",
          status: "failed",
          task_state: "requires_user_action",
          verification_status: "FAIL",
        },
        reply_kind: "ocr_task",
        required_action_type: "upload_missing_file",
        status: "action_required",
        task_state: "requires_user_action",
        verification_status: "FAIL",
      },
      { anchorMessageId: "assistant-1" },
    );

    expect(entry).toMatchObject({
      anchorMessageId: "assistant-1",
      businessResultGenerated: false,
      jobId: "job_ocr_1",
      primaryHref: "/app/tasks/job_ocr_1?ref_type=job",
      primaryKind: "task_detail",
      requiredActionType: "upload_missing_file",
      sourceSummary: "source_file - file_ocr_1",
    });
    expect(JSON.stringify(entry)).not.toContain("raw-token-must-not-leak");
  });

  it("maps backend action_state into structured action failure codes", () => {
    const entry = buildMainChatTaskActionEntry(
      {
        action_state: "expired",
        business_ref_id: "file_ocr_1",
        business_ref_type: "source_file",
        job_id: "job_ocr_1",
        job_type: "invoice_ocr",
        preview: {
          business_result_generated: false,
          primary_reason_code: "OCR_CORE_FIELDS_INSUFFICIENT",
          required_action_type: "upload_missing_file",
          status: "failed",
          task_state: "requires_user_action",
          verification_status: "FAIL",
        },
        reply_kind: "ocr_task",
        required_action_type: "upload_missing_file",
        status: "action_required",
        task_state: "requires_user_action",
        verification_status: "FAIL",
      },
      { anchorMessageId: "assistant-1" },
    );

    expect(entry).toMatchObject({
      actionFailureCode: "token_expired",
      primaryHref: "/app/pending",
      primaryKind: "pending",
    });
  });

  it("renders non-formal voucher failures with mark-invalid semantics", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatTaskActionCard, {
        copy: COPY,
        entry: buildEntry({
          actionDescriptionKey: "mark_invalid",
          actionFailureCode: "token_expired",
          primaryReasonCode: "NON_VOUCHER_DOCUMENT",
          requiredActionType: "mark_invalid",
        }),
        onDismiss: () => undefined,
        onOpen: () => undefined,
      }),
    );

    expect(html).toContain("Task needs attention");
    expect(html).toContain("No business result was generated from this file.");
    expect(html).toContain("Action error");
    expect(html).toContain("Action expired");
    expect(html).toContain("This file does not look like a usable formal voucher");
    expect(html).toContain("Open task detail");
    expect(html).not.toContain("supplier");
    expect(html).not.toContain("invoice date");
  });

  it("renders verifier and admin handoff with localized task-action copy", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatTaskActionCard, {
        copy: {
          ...COPY,
          fallbackActionDescription: "Review the latest task state from Pending.",
          fallbackReasonDescription: "The task needs review before finance can rely on the result.",
          reasonDescriptions: {
            verifier_unavailable:
              "The verifier is temporarily unavailable, so the result cannot be trusted yet.",
          },
          statusDescriptions: {
            FAIL: "Verification failed",
            requires_user_action: "Needs action",
          },
          actionDescriptions: {
            ...COPY.actionDescriptions,
            contact_admin:
              "Contact an administrator to restore the verifier before using the result.",
          },
        },
        entry: buildEntry({
          actionDescriptionKey: "fallback",
          primaryReasonCode: "verifier_unavailable",
          requiredActionType: "contact_admin",
        }),
        onDismiss: () => undefined,
        onOpen: () => undefined,
      }),
    );

    expect(html).toContain("The verifier is temporarily unavailable");
    expect(html).toContain("Contact an administrator");
    expect(html).toContain("Needs action");
    expect(html).not.toContain("verifier unavailable");
    expect(html).not.toContain("mainChat.");
  });

  it("uses safe fallback copy for future unknown reason and action codes", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatTaskActionCard, {
        copy: {
          ...COPY,
          fallbackActionDescription: "Review the latest task state from Pending.",
          fallbackReasonDescription: "The task needs review before finance can rely on the result.",
          reasonDescriptions: {},
          statusDescriptions: {},
        },
        entry: buildEntry({
          actionDescriptionKey: "fallback",
          primaryReasonCode: "future_backend_reason",
          requiredActionType: "future_backend_action",
        }),
        onDismiss: () => undefined,
        onOpen: () => undefined,
      }),
    );

    expect(html).toContain("The task needs review before finance can rely on the result.");
    expect(html).toContain("Review the latest task state from Pending.");
    expect(html).not.toContain("future backend reason");
    expect(html).not.toContain("future_backend_action");
  });

  it("maps a recommended admin action without changing RequiredActionType contracts", () => {
    const entry = buildMainChatTaskActionEntry(
      {
        job_id: "job_verifier_1",
        job_type: "invoice_ocr",
        preview: {
          business_result_generated: false,
          primary_reason_code: "verifier_unavailable",
          recommended_action: "contact_admin",
          status: "failed",
          task_state: "requires_user_action",
          verification_status: "FAIL",
        },
        reply_kind: "ocr_task",
        status: "failed",
      },
      { anchorMessageId: "assistant-1" },
    );

    expect(entry).toMatchObject({
      actionDescriptionKey: "contact_admin",
      primaryReasonCode: "verifier_unavailable",
      requiredActionType: null,
    });
  });

  it("falls back to Pending when the result has no task id", () => {
    const entry = buildMainChatTaskActionEntry(
      {
        job_type: "invoice_ocr",
        preview: {
          business_result_generated: false,
          primary_reason_code: "NON_VOUCHER_DOCUMENT",
          required_action_type: "mark_invalid",
          status: "failed",
        },
        reply_kind: "ocr_task",
        required_action_type: "mark_invalid",
        status: "action_required",
      },
      { anchorMessageId: "assistant-1" },
    );

    expect(entry).toMatchObject({
      primaryHref: "/app/pending",
      primaryKind: "pending",
      requiredActionType: "mark_invalid",
    });
  });

  it("falls back to Pending when a manual action has no action token", () => {
    const entry = buildMainChatTaskActionEntry(
      {
        business_ref_id: "file_ocr_1",
        business_ref_type: "source_file",
        job_id: "job_ocr_1",
        job_type: "invoice_ocr",
        preview: {
          business_result_generated: false,
          primary_reason_code: "NON_VOUCHER_DOCUMENT",
          required_action_type: "mark_invalid",
          status: "failed",
          task_state: "requires_user_action",
          verification_status: "FAIL",
        },
        reply_kind: "ocr_task",
        required_action_type: "mark_invalid",
        status: "action_required",
      },
      { anchorMessageId: "assistant-1" },
    );

    expect(entry).toMatchObject({
      jobId: "job_ocr_1",
      primaryHref: "/app/pending",
      primaryKind: "pending",
      requiredActionType: "mark_invalid",
    });
    expect(JSON.stringify(entry)).not.toContain("token");
  });

  it("does not create an OCR action entry for ordinary chat results", () => {
    expect(
      buildMainChatTaskActionEntry(
        {
          reply_kind: "plain_text",
          status: "completed",
        },
        { anchorMessageId: "assistant-plain" },
      ),
    ).toBeNull();
  });
});
