export const taskDetailMessagesEn = {
    backToPending: "Back to pending",
    description: "Inspect the current task projection, routing status, and next action without leaving the workspace.",
    errorDescription: "The task detail could not be loaded.",
    errorTitle: "Task detail unavailable",
    eyebrow: "Task Inbox",
    fields: {
      actionState: "Action state",
      due: "Due",
      job: "Job",
      latestUpdate: "Latest update",
      nextAction: "Next action",
      object: "Object",
      status: "Status",
      verification: "Verification",
    },
    guidance: {
      actionable: "This task is ready for your current workspace role. Review the latest status and continue from the linked task route if a deeper page is available.",
      expired: "This task is expired. Review the latest status here first, then relaunch or wait for a newer task version if follow-up work is still required.",
      notAllowed: "You can inspect the latest task state here, but the current action belongs to another role or actor and cannot be completed from this session.",
      openLatest: "A newer task version is available. Open the latest version before continuing so you do not act on a stale task card.",
      readonly: "This task is read only. Use this page to review the latest projection and then open the linked business page when a deeper detail route exists.",
    },
    loadingDescription: "Reading the current task detail from the backend task inbox.",
    loadingTitle: "Loading task detail",
    ocrCandidate: {
      confirmAccepted: "Fields were submitted for confirmation.",
      confirmError: "The confirmation could not be submitted.",
      confirming: "Confirming fields",
      emptyValue: "No value",
      fieldStatus: {
        candidate: "Candidate",
        confirmed: "Confirmed",
      },
      hint: {
        candidate: "These are OCR candidate values. They are not confirmed financial facts until you submit this action.",
        confirmed: "These OCR values were submitted for confirmation. Use the downstream invoice or ledger record as the final accounting state.",
      },
      reason: {
        generic: "Review required",
        LEGAL_ELEMENT_RISK: "Legal elements need review",
        TVA_RATE_OUT_OF_RANGE: "Tax rate needs review",
      },
      sectionTitle: {
        candidate: "Voucher candidate fields",
        confirmed: "Voucher confirmed fields",
      },
      source: {
        normalizedValue: "OCR normalized value",
      },
      status: {
        candidate: "Needs confirmation",
        confirmed: "Confirmed",
      },
      title: {
        candidate: "Voucher fields need confirmation",
        confirmed: "Voucher fields confirmed",
      },
    },
    title: "Task detail",
    whatHappensNext: "What happens next",
  } as const;
