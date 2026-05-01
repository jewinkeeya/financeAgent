export const workspaceMessagesEn = {
    assistant: {
      approval: {
        actionOne: "Summarize evidence",
        actionThree: "Explain policy rule",
        actionTwo: "Draft reject reason",
        intro: "I can summarize the evidence, explain the rule hit, and draft approval or rejection rationale for this service purchase.",
        label: "Approval",
      },
      dashboard: {
        actionOne: "Explain alerts",
        actionThree: "Compare reports",
        actionTwo: "Open pending",
        intro: "I can summarize operational risk, explain pending items, and point you to the safest next action.",
        label: "Dashboard",
      },
      invoices: {
        actionOne: "Explain warning",
        actionThree: "Draft supplement request",
        actionTwo: "Show match candidates",
        intro: "I can explain OCR warnings, compare match candidates, and suggest what finance should confirm before downstream processing.",
        label: "Invoices",
      },
      pending: {
        actionOne: "Prioritize queue",
        actionThree: "Retry safe failures",
        actionTwo: "Explain approval",
        intro: "I can sort this queue by business risk, explain why each item is pending, and draft the safest next step.",
        label: "Pending",
      },
      reports: {
        actionOne: "Explain warning",
        actionThree: "Open excluded items",
        actionTwo: "Compare previous",
        intro: "I can explain warnings, summarize exclusions, compare this version to the previous one, and answer variance questions.",
        label: "Reports",
      },
      transactions: {
        actionOne: "Explain matching",
        actionThree: "Draft next step",
        actionTwo: "Review evidence",
        intro: "I can explain linked approval evidence, compare matching signals, and draft the next settlement review step.",
        label: "Transactions",
      },
    },
  } as const;
