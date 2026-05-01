import { rulesManagementScaffoldCopyEn } from "../rules-management";

export const routesMessagesEn = {
    home: {
      description:
        "Web, Desktop, and Teams front-end routes for the PRD-backed finance workflow. Demo data is display-only; official business state still belongs to the backend.",
      openDashboard: "Open dashboard",
      title: "Demo workspace",
    },
    placeholder: {
      backToIndex: "Back to route index",
      businessSafe:
        "This route is reserved for PRD-backed implementation. It does not read, calculate, or write business data yet.",
      nextStep: "Next step",
      objectId: "Object ID",
      prepareFeatureImplementation: "Prepare feature implementation",
      route: "Route",
      routeSkeleton: "Route skeleton",
    },
    scaffold: {
      activation: {
        description: "Magic Link and invitation activation entry for company founders.",
        eyebrow: "Public entry",
        primaryAction: "Prepare activation form",
        title: "Activation",
      },
      approvals: { description: "Approval ticket list for status lookup, pending decisions, and audit traceability.", eyebrow: "Workspace", primaryAction: "Open approvals", title: "Approvals" },
      approvalDetail: {
        description: "Approval ticket detail for evidence, rule hits, timeline, comments, and node-scoped actions.",
        eyebrow: "Workspace",
        primaryAction: "Prepare approval action panel",
        title: "Approval Detail",
      },
      companySettings: {
        description: "Company configuration placeholder for reporting defaults, locale, fiscal year, and consent status.",
        eyebrow: "Settings",
        primaryAction: "Prepare company form",
        title: "Company Settings",
      },
      accountingProfile: {
        description: "Dedicated accounting profile maintenance for reporting defaults, industry mapping, and template routing diagnostics.",
        eyebrow: "Settings",
        primaryAction: "Open accounting profile",
        title: "Accounting profile settings",
      },
      bankAccounts: {
        description: "Management-only maintenance for the bank_accounts truth source used by reporting template routing.",
        eyebrow: "Settings",
        primaryAction: "Open bank account settings",
        title: "Bank account settings",
      },
      ...rulesManagementScaffoldCopyEn,
      dashboard: {
        description: "Operating summary, risk reminders, approval summary, and report entry points.",
        eyebrow: "Workspace",
        primaryAction: "Prepare dashboard widgets",
        title: "Dashboard",
      },
      demoInvite: {
        description: "Minimal demo operator entry for sending a Magic Link invitation to a company manager.",
        eyebrow: "Demo entry",
        primaryAction: "Prepare invitation form",
        title: "Magic Link Invitation",
      },
      invoiceDetail: {
        description: "Invoice detail placeholder for file preview, parsed fields, validation results, and match candidates.",
        eyebrow: "Artifacts",
        primaryAction: "Prepare invoice detail",
        title: "Invoice Detail",
      },
      invoices: {
        description: "Invoice and voucher OCR review, validation status, duplicate handling, and matching candidates.",
        eyebrow: "Artifacts",
        primaryAction: "Prepare invoice table",
        title: "Invoices",
      },
      login: {
        description: "Email code login entry for synced company members.",
        eyebrow: "Public entry",
        primaryAction: "Prepare login form",
        title: "Login",
      },
      mainChat: {
        description: "Primary AI conversation canvas for cross-module requests and result links.",
        eyebrow: "Workspace",
        primaryAction: "Prepare chat workspace",
        title: "Main Chat",
      },
      pending: {
        description: "Current queue for valid OCR, classification, reconciliation, approval, and supplement actions.",
        eyebrow: "Workspace",
        primaryAction: "Prepare pending queue",
        title: "Pending",
      },
      reportDetail: {
        description: "Report detail placeholder for versioned report output, warnings, disclaimer, and drill-down links.",
        eyebrow: "Artifacts",
        primaryAction: "Prepare report detail",
        title: "Report Detail",
      },
      reports: {
        description: "Report center for generated versions, warnings, disclaimers, and export entry points.",
        eyebrow: "Artifacts",
        primaryAction: "Prepare report list",
        title: "Reports",
      },
      teamsApprovals: {
        description: "Teams approvals list that mirrors the Web approvals entry and keeps the canonical approval read model visible in-tab.",
        eyebrow: "Teams Personal Tab",
        primaryAction: "Prepare approvals list",
        title: "Approvals",
      },
      teamsTaskDetail: {
        description: "Teams task detail placeholder for object summary, missing items, timeline, and lightweight actions.",
        eyebrow: "Teams Personal Tab",
        primaryAction: "Prepare task detail",
        title: "Task Detail",
      },
      teamsTasks: {
        description: "Persistent Teams task list for employee supplements, status checks, and manager light approvals.",
        eyebrow: "Teams Personal Tab",
        primaryAction: "Prepare task list",
        title: "My Tasks",
      },
      transactionDetail: {
        description: "Transaction detail placeholder for classification source, rationale, candidates, and linked evidence.",
        eyebrow: "Artifacts",
        primaryAction: "Prepare transaction detail",
        title: "Transaction Detail",
      },
      transactions: {
        description: "Imported bank transactions, classification status, reconciliation status, and correction entry.",
        eyebrow: "Artifacts",
        primaryAction: "Prepare transaction table",
        title: "Transactions",
      },
    },
    surfaces: {
      artifact: "Artifacts",
      public: "Public flow",
      settings: "Settings",
      teams: "Teams Tab",
      workspace: "Web / Desktop",
    },
  } as const;
