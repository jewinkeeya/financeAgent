import { mainChatApprovalSubmitMessagesEn } from "../main-chat-approval-submit";

export const mainChatMessagesEn = {
    approvalSubmit: mainChatApprovalSubmitMessagesEn,
    // AI 编辑注释：Main Chat 首屏 composer 下方固定展示这些入口。
    // 文案只用于发起对话请求，不代表前端可直接计算或写入财务结果。
    quickActions: {
      analysis: {
        label: "Analysis",
        message: "Summarize the current finance workspace risks.",
      },
      reports: {
        label: "Reports",
        message: "Open the report center and explain the latest warnings.",
      },
    },
    taskAction: {
      actionDescriptions: {
        approve_request: "Open the approval task before deciding.", confirm_fields: "Confirm the extracted fields in the task detail before downstream processing.", contact_admin: "Contact an administrator to restore the verifier before using the result.", correct_classification: "Review the classification task before downstream processing.", mark_invalid: "Open the task detail to mark the file invalid or attach a formal voucher.", resolve_duplicate: "Resolve the duplicate from the task detail.", return_for_supplement: "Open the task detail to request supporting materials.", review_report_warning: "Review the report warning in the task detail.", upload_materials: "Upload supporting materials from the task detail.", upload_missing_file: "Upload the missing formal file from the task detail.",
      },
      actionDirectionLabel: "Next action",
      businessResultNotGenerated: "No business result was generated from this file.",
      dismissLabel: "Dismiss task card",
      fallbackActionDescription: "Review the latest task state from Pending before relying on the result.",
      fallbackReasonDescription: "The task needs review before finance can rely on the result.",
      fallbackSummary: "Uploaded finance file",
      fieldLabels: { actionFailure: "Action issue", job: "Job ID", reason: "Risk reason", status: "Task status", verification: "Verification" },
      markInvalidDescription: "This file does not look like a usable formal voucher. Open the task detail to mark it invalid or upload a formal voucher.",
      primaryOpenPending: "Open Pending",
      primaryOpenTask: "Open task detail",
      reasonDescriptions: {
        NON_VOUCHER_DOCUMENT: "The file is supporting material, not a formal voucher that can create a finance result.", OCR_CORE_FIELDS_INSUFFICIENT: "Required voucher fields are missing or too uncertain for downstream processing.", verifier_unavailable: "The verifier is temporarily unavailable, so the result cannot be trusted yet.",
      },
      statusDescriptions: {
        FAIL: "Verification failed", PASS: "Verified", WARN: "Verified with warnings", cancelled: "Cancelled", expired: "Expired", failed: "Failed", forbidden: "Action unavailable", pending: "Pending", queued: "Queued", requires_user_action: "Needs action", running: "Running", succeeded: "Completed", token_expired: "Action expired", validation_error: "Action validation failed", version_mismatch: "Newer task version available", wrong_actor: "Different owner required",
      },
      title: "Task needs attention",
    },
  } as const;
