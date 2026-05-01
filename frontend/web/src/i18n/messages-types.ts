import type { LocaleCode } from "./locales";
import type { ArtifactsMessages } from "./messages-types/artifacts";
import type { InvoiceCheckerReasonMessages } from "./messages/invoice-checker-reason";
import type { ScaffoldRouteCopyKey } from "../lib/scaffold-routes";

export type AppMessages = {
  auth: {
    language: {
      title: string;
    };
    login: {
      codePlaceholder: string;
      eyebrow: string;
      emailPlaceholder: string;
      errorCodeRequired: string;
      errorInvalidEmail: string;
      errorServiceUnavailable: string;
      helper: string;
      loginButton: string;
      loggingIn: string;
      metaLabel: string;
      metaText: string;
      previewCode: string;
      resendCountdown: string;
      sendCode: string;
      sendingCode: string;
      signedIn: string;
      subtitle: string;
      verificationCode: string;
      workEmail: string;
    };
    invite: {
      button: string;
      codeLabel: string;
      codePlaceholder: string;
      eyebrow: string;
      idle: string;
      magicLinkValidating: string;
      metaLabel: string;
      metaText: string;
      validating: string;
    };
    demoInvite: {
      button: string;
      emailLabel: string;
      emailPlaceholder: string;
      eyebrow: string;
      idle: string;
      inviteCode: string;
      magicLink: string;
      metaLabel: string;
      metaText: string;
      sending: string;
    };
    setup: {
      business: string;
      businessHint: string;
      button: string;
      company: string;
      companyName: string;
      companyNamePlaceholder: string;
      consent: string;
      creating: string;
      defaultError: string;
      errorConsentRequired: string;
      eyebrowDraft: string;
      eyebrowReady: string;
      notice: string;
      readyMessage: string;
      scale: string;
      scaleHint: string;
      subtitle: string;
      title: string;
    };
  };
  common: {
    cancel: string;
    close: string;
    loading: string;
    never: string;
    retry: string;
    save: string;
    saving: string;
  };
  navigation: {
    artifactsGroup: string;
    approvals: string;
    collapseSidebar: string;
    dashboard: string;
    inbox?: string;
    invoices: string;
    mainChat: string;
    logout: string;
    pending: string;
    postingFlow: string;
    reconciliation: string;
    reports: string;
    settings: string;
    expandSidebar: string;
    transactions: string;
    workspaceHome: string;
    workspaceGroup: string;
  };
  workspace: {
    assistant: {
      approval: {
        actionOne: string;
        actionThree: string;
        actionTwo: string;
        intro: string;
        label: string;
      };
      dashboard: {
        actionOne: string;
        actionThree: string;
        actionTwo: string;
        intro: string;
        label: string;
      };
      invoices: {
        actionOne: string;
        actionThree: string;
        actionTwo: string;
        intro: string;
        label: string;
      };
      pending: {
        actionOne: string;
        actionThree: string;
        actionTwo: string;
        intro: string;
        label: string;
      };
      reports: {
        actionOne: string;
        actionThree: string;
        actionTwo: string;
        intro: string;
        label: string;
      };
      transactions: {
        actionOne: string;
        actionThree: string;
        actionTwo: string;
        intro: string;
        label: string;
      };
    };
  };
  mainChat: {
    // AI 编辑注释：公开版裁剪了 forecast 模块，所以 quick action 类型只保留
    // 仍可公开运行的分析和报表入口，避免文案层重新暴露已移除的测算能力。
    quickActions: {
      analysis: { label: string; message: string };
      reports: { label: string; message: string };
    };
    approvalSubmit: MainChatApprovalSubmitMessages;
    taskAction: MainChatTaskActionMessages;
  };
  invoice_checker_reason: InvoiceCheckerReasonMessages;
  dashboard: {
    expenseBreakdown: Record<
      "amountColumn" | "awaitingField" | "categoryColumn" | "categoryUnavailableShort" | "count" | "description" | "externalPurchase" | "noApplications" | "rankingTitle" | "reimbursement" | "reimbursementCategories" | "shareColumn" | "shareTitle" | "title",
      string
    > & { categories: Record<"meals" | "office" | "transport" | "travel", string> };
    monthEnd: Record<
      "description" | "finalStep" | "finalWaiting" | "finalized" | "reconciliationClear" | "reconciliationPending" | "reconciliationStep" | "reportGenerated" | "reportStep" | "reportWaiting" | "sourceInProgress" | "sourceReady" | "sourceStep" | "sourceWaiting" | "title",
      string
    > & { status: Record<"done" | "waiting" | "working", string> };
    open: string;
    overview: Record<"applicationCount" | "applicationExpenseTotal" | "applicationIncomeTotal" | "description" | "expenseAmount" | "fromApplications" | "fromMonthEndReport" | "incomeAmount" | "scope" | "title" | "unavailable", string>;
    page: { title: string };
    pending: Record<"approval" | "description" | "empty" | "reconciliation" | "reportGeneration" | "title" | "viewDetails", string> & { table: Record<"action" | "item" | "status" | "type", string> };
    states: Record<"error" | "loading", string>;
    trend: Record<"description" | "empty" | "expense" | "income" | "title", string>;
  };
  pending: {
    backToDashboard: string;
    detail: {
      actionTitle: string;
      decisionContextTitle: string;
      emptyDescription: string;
      emptyTitle: string;
      overviewTitle: string;
      trackingTitle: string;
      title: string;
      whyPendingTitle: string;
    };
    due: string;
    jobTypes: {
      approval: string;
      bankStatementParse: string;
      classification: string;
      exportPrepare: string;
      invoiceOcr: string;
      reconciliation: string;
      reportGeneration: string;
    };
    open: string;
    confirmFields: string;
    openLatest: string;
    list: {
      description: string;
      noDue: string;
      title: string;
    };
    pagination: {
      nextPage: string;
      pageSummary: string;
      previousPage: string;
    };
    page: {
      description: string;
      eyebrow: string;
      title: string;
    };
    priority: {
      high: string;
      low: string;
      medium: string;
    };
    sections: {
      all: {
        description: string;
        title: string;
      };
      approvals: {
        description: string;
        title: string;
      };
      others: {
        description: string;
        title: string;
      };
    };
    states: {
      emptyDescription: string;
      emptyTitle: string;
      errorDescription: string;
      errorTitle: string;
      loadingDescription: string;
      loadingTitle: string;
    };
    status: {
      actionable: string;
      expired: string;
      notAllowed: string;
      openLatest: string;
      readonly: string;
    };
    summary: {
      approvalsDescription: string;
      approvalsLabel: string;
      dueSoonDescription: string;
      dueSoonLabel: string;
      highPriorityDescription: string;
      highPriorityLabel: string;
      othersDescription: string;
      othersLabel: string;
      title: string;
      totalDescription: string;
      totalLabel: string;
    };
    table: {
      action: string;
      description: string;
      due: string;
      owner: string;
      reason: string;
      purpose: string;
      task: string;
      object: string;
      priority: string;
      status: string;
      submitter: string;
      type: string;
    };
  };
  approvalsList: {
    actions: {
      handle: string;
      view: string;
    };
    emptyValue: string;
    filters: {
      all: string; draft: string; actionRequired: string;
      reviewedByMe: string;
      scopeLabel: string;
      submittedByMe: string;
    };
    pagination: {
      nextPage: string;
      of: string;
      page: string;
      previousPage: string;
    };
    page: {
      description: string;
      eyebrow: string;
      title: string;
    };
    states: {
      emptyDescription: string;
      emptyTitle: string;
      errorDescription: string;
      errorTitle: string;
      loadingDescription: string;
      loadingTitle: string;
    };
    table: {
      action: string;
      amount: string;
      applicant: string;
      approval: string;
      purpose: string;
      status: string;
    };
    ticketTypeLabels: Record<string, string>;
    titleFallbacks: Record<string, string>;
  };
  taskDetail: {
    backToPending: string;
    description: string;
    errorDescription: string;
    errorTitle: string;
    eyebrow: string;
    fields: {
      actionState: string;
      due: string;
      job: string;
      latestUpdate: string;
      nextAction: string;
      object: string;
      status: string;
      verification: string;
    };
    guidance: {
      actionable: string;
      expired: string;
      notAllowed: string;
      openLatest: string;
      readonly: string;
    };
    loadingDescription: string;
    loadingTitle: string;
    ocrCandidate: {
      confirmAccepted: string;
      confirmError: string;
      confirming: string;
      emptyValue: string;
      fieldStatus: {
        candidate: string;
        confirmed: string;
      };
      hint: {
        candidate: string;
        confirmed: string;
      };
      reason: {
        generic: string;
        LEGAL_ELEMENT_RISK: string;
        TVA_RATE_OUT_OF_RANGE: string;
      };
      sectionTitle: {
        candidate: string;
        confirmed: string;
      };
      source: {
        normalizedValue: string;
      };
      status: {
        candidate: string;
        confirmed: string;
      };
      title: {
        candidate: string;
        confirmed: string;
      };
    };
    title: string;
    whatHappensNext: string;
  };
  approval: {
    amount: string; applicant: string; applicantSummary: string;
    auditActionApproved: string; auditActionClosed: string; auditActionRejected: string;
    auditActionReturned: string; auditActionSubmitted: string; auditActionSupplemented: string;
    auditBadgeResubmitted: string; auditEntryTitle: string; auditNoComment: string;
    auditReturnedTo: string; auditRoundVersion: string; auditTrail: string;
    approvalActions: string; approvalDetails: string; approvalInformation: string;
    attentionPoints: string; approve: string; backToApprovals: string; backToPending: string;
    closeApproval: string; closeReturnedApproval: string;
    closeReturnedApprovalConfirmDescription: string; closeReturnedApprovalConfirmTitle: string;
    commentPlaceholder: string; confirmActionConfirmButton: string;
    confirmActionDescription: string; confirmActionTitle: string;
    currentNode: string; collectionBankReferenceLabel: string; collectionContractLabel: string;
    collectionCustomerLabel: string; collectionReceivedAmountLabel: string; decision: string; decisionComment: string;
    deleteDraft: string; deleteDraftConfirmDescription: string; deleteDraftConfirmTitle: string;
    defaultApprovalTitle: string;
    draftActions: string; draftActionsDescription: string; draftAmountInvalid: string; draftSaved: string;
    evidencePack: string; eyebrow: string; externalReference: string; invoiceNumber: string;
    matchedTransaction: string; missingFields: string; missingFieldsPlaceholder: string;
    noActionLogs: string; noEvidence: string; noRuleHits: string; noVoucherInformation: string;
    noWorkflowContext: string; ocrEvidence: string; processProgress: string; purposeDescription: string;
    reconciliationStatus: string; reject: string; reloadDetail: string; returnAction: string;
    returnCommentRequired: string; returnTargetApplicant: string; returnTargetDepartmentReview: string;
    returnTo: string; resubmitApproval: string; riskTags: string; requestInfo: string;
    reviewChecks: string; reviewNotes: string; runningAction: string;
    ruleHits: string; saveDraft: string; savingDraft: string;
    sourceDocument: string; status: string; supplementActionsDescription: string;
    supplementUploadAuthRequired: string; supplementUploadFailed: string;
    supplementUploadFileTooLarge: string; supplementUploadUnsupportedFormat: string;
    supportingEvidence: string; submitDraftApproval: string;
    supplier: string; supplierLegalId: string; taxId: string; payeeAccountNumber: string; payeeBankCode: string; contractRef: string; quoteRef: string; serviceType: string; ticketType: string; timeline: string;
    timelineActorDepartmentApprover: string; timelineActorFinanceApprover: string;
    timelineActorOwnerApprover: string; timelineDecisionApproved: string; timelineDecisionClosed: string;
    timelineDecisionRejected: string; timelineDecisionReturned: string; timelineDecisionSubmitted: string;
    timelineStepDepartmentReview: string; timelineStepFinanceReview: string; timelineStepFinished: string;
    timelineStepOwnerReview: string; timelineStepStatusCompleted: string; timelineStepStatusCurrent: string;
    timelineStepStatusPending: string; timelineStepSubmitted: string;
    timelineWaitingApplicantResubmission: string; timelineWaitingDepartmentApproval: string;
    timelineWaitingDepartmentReApproval: string; timelineWaitingFinanceApproval: string;
    timelineWaitingFinanceReApproval: string; timelineWaitingOwnerApproval: string;
    uploadedMaterials: string; uploadInvoiceAndMaterials: string; uploadingMaterials: string;
    voucherDateLabel: string; voucherFallbackFileName: string; voucherFieldUnknown: string;
    voucherInformation: string; voucherInformationDescription: string; voucherMerchantLabel: string;
    voucherPurposeMeta: string; voucherPurposePrimary: string; voucherPurposeSecondary: string;
    voucherPurposeTitle: string; voucherRuleMeta: string; voucherRulePrimaryFallback: string;
    voucherRuleSecondary: string; voucherSourceOcr: string; voucherStatusBound: string;
    voucherStatusChecked: string; voucherStatusConfirmed: string; voucherStatusFailed: string;
    voucherStatusProcessing: string; voucherStatusReviewNeeded: string; voucherStatusUnknown: string;
    voucherTaxIncludedLabel: string; voucherTypeFallback: string; voucherTypeLabel: string;
    voucherViewAction: string; workflowContext: string;
  };
  // AI 编辑注释：Artifacts schema 已拆到独立类型文件，避免主 messages-types
  // 在新增 Posting Flow 文案时越过 1500 行治理线；这里只保留聚合引用。
  artifacts: ArtifactsMessages;
  teams: {
    backToTasks: string;
    description: string;
    emptyDescription: string;
    emptyTitle: string;
    errorDescription: string;
    errorTitle: string;
    fields: {
      actionState: string;
      due: string;
      job: string;
      latestUpdate: string;
      nextAction: string;
      object: string;
      status: string;
      verification: string;
    };
    guidance: {
      actionable: string;
      expired: string;
      notAllowed: string;
      ocrActive: string;
      ocrExpired: string;
      ocrHandoff: string;
      ocrReadonly: string;
      ocrSuperseded: string;
      openLatest: string;
      readonly: string;
    };
    loadingDescription: string;
    loadingTitle: string;
    myTasks: string;
    noTask: string;
    openCount: string;
    openLatest: string;
    openTask: string;
    personalTab: string;
    refreshList: string;
    status: {
      actionable: string;
      expired: string;
      notAllowed: string;
      ocrActive: string;
      ocrExpired: string;
      ocrHandoff: string;
      ocrReadonly: string;
      ocrSuperseded: string;
      openLatest: string;
      readonly: string;
    };
    taskDetail: string;
    title: string;
    whatHappensNext: string;
  };
  routes: {
    home: {
      description: string;
      openDashboard: string;
      title: string;
    };
    placeholder: {
      backToIndex: string;
      businessSafe: string;
      nextStep: string;
      objectId: string;
      prepareFeatureImplementation: string;
      route: string;
      routeSkeleton: string;
    };
    scaffold: Record<
      ScaffoldRouteCopyKey,
      {
        description: string;
        eyebrow: string;
        primaryAction: string;
        title: string;
      }
    >;
    surfaces: Record<"artifact" | "public" | "settings" | "teams" | "workspace", string>;
  };
  errors: {
    checkingSession: string;
    noPermission: {
      backToDashboard: string;
      currentRoleLabel: string;
      description: string;
      eyebrow: string;
      requiredAllActionsLabel: string;
      requiredAnyActionsLabel: string;
      requiredRolesLabel: string;
      roleLabels: {
        department_head: string;
        employee: string;
        finance: string;
        owner: string;
        system: string;
      };
      title: string;
    };
    teamsAccessDenied: {
      description: string;
      eyebrow: string;
      title: string;
    };
    teamsAuthUnavailable: {
      description: string;
      diagnosticLabel: string;
      eyebrow: string;
      title: string;
    };
    notFound: {
      backToIndex: string;
      eyebrow: string;
      title: string;
    };
  };
  settings: {
    page: {
      description: string;
      title: string;
    };
    companyPage: {
      description: string;
      title: string;
    };
    accountingProfilePage: {
      accountingStandard: string;
      backToCompany: string;
      chartVersion: string;
      countryCode: string;
      description: string;
      editableNotice: string;
      entryDescription: string;
      entryTitle: string;
      fiscalYearStart: string;
      formDescription: string;
      formTitle: string;
      functionalCurrency: string;
      industryType: string;
      isActive: string;
      lastUpdated: string;
      legacyIndustryBadge: string;
      legacyIndustryWarning: string;
      notes: string;
      openProfile: string;
      reportRegime: string;
      save: string;
      saving: string;
      statusActive: string;
      statusInactive: string;
      summaryTitle: string;
      title: string;
      templateRoutingControlledByBankAccount: string;
      templateRoutingDescription: string;
      templateRoutingExpectedReportRegime: string;
      templateRoutingKnown: string;
      templateRoutingMissing: string;
      templateRoutingTitle: string;
      templateRoutingUnknown: string;
      viewOnlyNotice: string;
      warningConflictingEnterpriseType: string;
      warningMissingEnterpriseType: string;
      warningReportRegimeConflict: string;
      warningsDescription: string;
      warningsTitle: string;
      noWarnings: string;
    };
    bankAccountsPage: {
      accountsDescription: string;
      accountsTitle: string;
      backToCompany: string;
      countryCode: string;
      countryCodePlaceholder: string;
      createAccount: string;
      createFormTitle: string;
      currentReportRegime: string;
      description: string;
      displayName: string;
      displayNamePlaceholder: string;
      editAccount: string;
      editFormTitle: string;
      emptyDescription: string;
      emptyTitle: string;
      enterpriseType: string;
      enterpriseTypeHint: string;
      enterpriseTypeOptions: Record<"grande" | "micro" | "moyenne" | "petite" | "unknown", string>;
      entryDescription: string;
      entryTitle: string;
      expectedReportRegime: string;
      formDescription: string;
      none: string;
      noWarnings: string;
      openAccountingProfile: string;
      openPage: string;
      overviewDescription: string;
      overviewTitle: string;
      reportRegimeValues: Record<"abrege" | "base", string>;
      resetDraft: string;
      saving: string;
      table: {
        actions: string;
        countryCode: string;
        displayName: string;
        enterpriseType: string;
        updatedAt: string;
      };
      templateRouteEnterpriseType: string;
      title: string;
      totalAccounts: string;
      updateAccount: string;
      warningBadge: string;
      warningClearBadge: string;
      warningCount: string;
      warningDescription: string;
      warningMessages: Record<
        | "conflicting_enterprise_type"
        | "missing_accounting_profile_context"
        | "missing_enterprise_type"
        | "report_regime_enterprise_type_conflict",
        string
      >;
      warningTitle: string;
    };
    rulesPage: {
      actions: string;
      activeRules: string;
      archivedRules: string;
      archive: string;
      backToCompany: string;
      counterpartyAndRule: string;
      createRule: string;
      description: string;
      edit: string;
      emptyDescription: string;
      emptyTitle: string;
      entryDescription: string;
      entryTitle: string;
      industryAny: string;
      openPage: string;
      reactivate: string;
      scopeAndStatus: string;
      searchLabel: string;
      searchPlaceholder: string;
      statusActive: string;
      statusAll: string;
      statusArchived: string;
      targetPcg: string;
      title: string;
      totalRules: string;
      updatedAt: string;
    };
    rulesDrawer: {
      applyToFuture: string;
      applyToFutureHint: string;
      confidence: string;
      confidenceHint: string;
      counterpartyName: string;
      counterpartyPlaceholder: string;
      createTitle: string;
      currentStatus: string;
      descriptionCreate: string;
      descriptionEdit: string;
      editTitle: string;
      hitCount: string;
      industryType: string;
      industryTypePlaceholder: string;
      loadingRule: string;
      pcgCode: string;
      pcgCodePlaceholder: string;
      reasoning: string;
      reasoningPlaceholder: string;
      saveCreate: string;
      saveUpdate: string;
    };
    teamPage: {
      description: string;
      resyncMembers: string;
      resyncing: string;
      title: string;
    };
    pcgPage: {
      actions: string;
      activeCategories: string;
      backToCompany: string;
      classPrefix: string;
      codeAndClass: string;
      createCategory: string;
      description: string;
      edit: string;
      emptyDescription: string;
      emptyTitle: string;
      entryDescription: string;
      entryTitle: string;
      inactiveCategories: string;
      labels: string;
      needsInvoiceNo: string;
      needsInvoiceYes: string;
      openCatalog: string;
      scopeAndBucket: string;
      searchLabel: string;
      searchPlaceholder: string;
      statusActive: string;
      statusAll: string;
      statusDisabled: string;
      statusEnabled: string;
      statusInactive: string;
      title: string;
      totalCategories: string;
      updatedAt: string;
    };
    pcgDrawer: {
      accountingStandard: string;
      allowManualClassification: string;
      allowManualClassificationHint: string;
      balanceDirection: string;
      balanceDirectionCredit: string;
      balanceDirectionDebit: string;
      balanceDirectionHint: string;
      balanceDirectionMixed: string;
      balanceDirectionNone: string;
      chartVersion: string;
      color: string;
      createTitle: string;
      descriptionCreate: string;
      descriptionEdit: string;
      displayNameEn: string;
      displayNameFr: string;
      displayNameSme: string;
      displayNameZh: string;
      editTitle: string;
      icon: string;
      industryScope: string;
      industryScopeHint: string;
      industryScopePlaceholder: string;
      isActive: string;
      isActiveHint: string;
      labelEn: string;
      labelFr: string;
      labelZh: string;
      legalRef: string;
      needsInvoice: string;
      needsInvoiceHint: string;
      pcgClass: string;
      pcgCode: string;
      reportBucket: string;
      saveCreate: string;
      saveUpdate: string;
    };
    teamIntegration: {
      clientId: string;
      clientSecret: string;
      connectionStatusValues: Record<
        "configured" | "connected" | "error" | "failed" | "not_configured" | "success",
        string
      >;
      description: string;
      edit: string;
      editDescription: string;
      editTitle: string;
      hideSecret: string;
      keepCurrentSecret: string;
      notConfigured: string;
      resyncMembers: string;
      save: string;
      saving: string;
      secretHint: string;
      secretReplaceLabel: string;
      showSecret: string;
      storedSecurely: string;
      tenantId: string;
      title: string;
    };
    personalAccount: {
      email: string;
      inviteCode: string;
      role: string;
      title: string;
    };
    companyInformation: {
      companyName: string;
      companySize: string;
      companySizeHint: string;
      edit: string;
      language: string;
      languageHint: string;
      mainBusiness: string;
      mainBusinessHint: string;
      sectionTitle: string;
    };
    language: {
      saving: string;
      selected: string;
      title: string;
    };
    team: {
      bindingNoteBound: string;
      bindingNotePending: string;
      connectionStatus: string;
      description: string;
      lastSynced: string;
      syncRulesTitle: string;
      title: string;
    };
    memberManagement: {
      addMember: string;
      actionBound: string;
      actionPending: string;
      bindingNoteBound: string;
      bindingNotePending: string;
      bindingStatus: string;
      boundMembers: string;
      description: string;
      editMember: string;
      managedInSettings: string;
      memberProfile: string;
      role: string;
      pendingMembers: string;
      sectionTitle: string;
      sourceLabel: string;
      syncLabel: string;
      totalMembers: string;
    };
    companyDrawer: {
      cancel: string;
      description: string;
      chooseIndustryPath: string;
      selectCompanySize: string;
      industryCategory: string;
      industryClass: string;
      industryDivision: string;
      mainBusinessHint: string;
      selectIndustryCategory: string;
      selectIndustryClass: string;
      selectIndustryDivision: string;
      selectedPath: string;
      save: string;
      title: string;
    };
    teamDrawer: {
      boundNote: string;
      cancel: string;
      createDescription: string;
      createTitle: string;
      description: string;
      editTitle: string;
      email: string;
      emailPlaceholder: string;
      name: string;
      namePlaceholder: string;
      pendingNote: string;
      role: string;
      roleHint: string;
      saveCreate: string;
      save: string;
      title: string;
      bindingStatus: string;
    };
    logout: {
      label: string;
    };
    options: {
      bindingStatus: Record<"Bound" | "Pending", string>;
      companyScale: Record<"large" | "medium" | "micro" | "small", string>;
      industry: Record<"professional_services" | "restaurant" | "retail" | "software_services" | "unknown", string>;
      industryTaxonomy: Partial<Record<string, string>>;
      locale: Record<LocaleCode, string>;
      role: Record<"department_head" | "employee" | "external_reviewer" | "finance" | "owner" | "system", string>;
    };
    errors: {
      loadSettings: string;
      loadTeam: string;
      resyncTeam: string;
      saveAccountingProfile: string;
      saveCompany: string;
      saveMember: string;
    };
  };
};

type MainChatTaskActionMessages = {
  actionDescriptions: Record<
    | "approve_request"
    | "confirm_fields"
    | "contact_admin"
    | "correct_classification"
    | "mark_invalid"
    | "resolve_duplicate"
    | "return_for_supplement"
    | "review_report_warning"
    | "upload_materials"
    | "upload_missing_file",
    string
  >;
  actionDirectionLabel: string;
  businessResultNotGenerated: string;
  dismissLabel: string;
  fallbackActionDescription: string;
  fallbackReasonDescription: string;
  fallbackSummary: string;
  fieldLabels: {
    actionFailure: string;
    job: string;
    reason: string;
    status: string;
    verification: string;
  };
  markInvalidDescription: string;
  primaryOpenPending: string;
  primaryOpenTask: string;
  reasonDescriptions: Record<
    "NON_VOUCHER_DOCUMENT" | "OCR_CORE_FIELDS_INSUFFICIENT" | "verifier_unavailable",
    string
  >;
  statusDescriptions: Record<
    | "FAIL"
    | "PASS"
    | "WARN"
    | "cancelled"
    | "expired"
    | "failed"
    | "forbidden"
    | "pending"
    | "queued"
    | "requires_user_action"
    | "running"
    | "succeeded"
    | "token_expired"
    | "validation_error"
    | "version_mismatch"
    | "wrong_actor",
    string
  >;
  title: string;
};

type MainChatApprovalSubmitMessages = {
  accountStatusLabels: Record<
    "account_changed" | "identified" | "missing" | "pending" | "unknown" | "unverified" | "verified",
    string
  >;
  accountStatusFallback: string;
  cancel: string;
  cardStatusLabels: Record<
    | "draft"
    | "forbidden"
    | "ocr_failed"
    | "ocr_pending"
    | "ocr_pending_confirmation"
    | "stale"
    | "submit_failed"
    | "submitted",
    string
  >;
  confirmSubmit: string;
  confirmTitle: string;
  // AI 编辑注释：Main Chat 审批提交卡现在支持后端 canonical `customer_collection`。
  // 这里同步类型约束，防止 locale 包漏补回款标题、字段或类型文案。
  descriptionLabels: Record<"customer_collection" | "expense_claim" | "service_purchase_request", string>;
  detailLink: string;
  duplicateNoticeDescription: string;
  duplicateNoticeTitle: string;
  duplicateSummaryLabels: Record<"amount" | "applicant" | "evidenceCount" | "status" | "uploadedFile", string>;
  evidenceColumnLabels: Record<"fields" | "source" | "status", string>;
  evidenceDetailLabels: Record<"amount" | "date" | "merchant" | "name" | "type", string>;
  evidenceFieldLabels: Record<
    | "amount_ttc"
    | "category_id"
    | "confirmation_status"
    | "currency"
    | "document_type"
    | "invoice_date"
    | "invoice_number"
    | "pcg_account"
    | "supplier_name"
    | "verification_status",
    string
  >;
  evidenceReviewActionsTitle: string;
  evidenceReviewClose: string;
  evidenceReviewDescription: string;
  evidenceReviewEmpty: string;
  evidenceReviewFieldsTitle: string;
  evidenceReviewOpen: string;
  evidenceReviewSave: string;
  evidenceReviewSaving: string;
  evidenceReviewError: string;
  evidenceReviewRisksTitle: string;
  evidenceReviewReasonLabels: Record<"missingAmount" | "missingCurrency" | "missingInvoiceDate" | "missingSupplier" | "reviewRequired", string>;
  evidenceReviewTitle: string;
  evidenceDescription: string;
  evidenceTitle: string;
  fieldEmptyValue: string;
  fieldLabels: Record<"amount" | "applicant" | "customer" | "expectedPaymentDate" | "expenseDate" | "paymentAccount" | "supplier", string>;
  locateOriginalCard: string;
  noSubmitAction: string;
  riskIntro: string;
  resultStatusLabels: Record<
    | "accepted"
    | "department_review"
    | "finance_review"
    | "owner_review"
    | "pending_department_head"
    | "pending_finance"
    | "pending_owner",
    string
  >;
  stateDescriptions: Record<
    | "draft"
    | "forbidden"
    | "ocr_failed"
    | "ocr_pending"
    | "ocr_pending_confirmation"
    | "stale"
    | "submit_failed"
    | "submitted",
    string
  >;
  statusLabels: Record<
    "confirmed" | "failed" | "hint" | "needs_review" | "pending" | "processing" | "recognized" | "unknown",
    string
  >;
  submitApproval: string;
  submitting: string;
  ticketTitleFallbacks: Record<"customer_collection" | "expense_claim" | "service_purchase_request", string>;
  ticketTypeLabels: Record<"customer_collection" | "expense_claim" | "service_purchase_request", string>;
};
