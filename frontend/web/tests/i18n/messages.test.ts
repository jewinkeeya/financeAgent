import { describe, expect, it } from "vitest";

import { MESSAGE_CATALOG, getMessagesForLocale } from "../../src/i18n/messages";
import {
  INVOICE_CHECKER_REASON_CODES,
  INVOICE_CHECKER_SUGGESTED_ACTION_KEYS,
} from "../../src/i18n/messages/invoice-checker-reason";
import { LOCALE_CODES, isLocaleCode } from "../../src/i18n/locales";

describe("internationalized messages", () => {
  it("exposes English and French as supported UI locales", () => {
    expect(LOCALE_CODES).toEqual(["en-US", "fr-FR"]);
    expect(Object.keys(MESSAGE_CATALOG)).toEqual(["en-US", "fr-FR"]);
    expect(isLocaleCode("zh-CN")).toBe(false);
  });

  it("loads localized navigation and settings copy by locale", () => {
    expect(getMessagesForLocale("en-US").navigation.settings).toBe("Settings");
    expect(getMessagesForLocale("fr-FR").navigation.settings).toBe("Paramètres");
    expect(getMessagesForLocale("en-US").navigation.approvals).toBe("Approvals");
    expect(getMessagesForLocale("fr-FR").navigation.approvals).toBe("Approbations");

    expect(getMessagesForLocale("en-US").settings.page.title).toBe("Settings");
    expect(getMessagesForLocale("fr-FR").settings.page.title).toBe("Paramètres");
    expect(getMessagesForLocale("en-US").settings.accountingProfilePage.title).toBe(
      "Accounting profile settings",
    );
    expect(getMessagesForLocale("fr-FR").settings.accountingProfilePage.title).toBe(
      "Paramètres du profil comptable",
    );
    expect(getMessagesForLocale("en-US").settings.bankAccountsPage.title).toBe(
      "Bank account settings",
    );
    expect(getMessagesForLocale("fr-FR").settings.bankAccountsPage.title).toBe(
      "Paramètres des comptes bancaires",
    );

    expect(getMessagesForLocale("fr-FR").common.close).toBe("Fermer");
  });

  it("loads localized approval list copy by locale", () => {
    const enApprovals = getMessagesForLocale("en-US").approvalsList;
    const frApprovals = getMessagesForLocale("fr-FR").approvalsList;

    expect(enApprovals.page.title).toBe("Approvals");
    expect(frApprovals.page.title).toBe("Approbations");
    expect(enApprovals.filters.all).toBe("All");
    expect(enApprovals.filters.draft).toBe("Draft");
    expect(enApprovals.filters.actionRequired).toBe("Needs my action");
    expect(enApprovals.filters.submittedByMe).toBe("Created by me");
    expect(enApprovals.filters.reviewedByMe).toBe("Reviewed by me");
    expect(enApprovals.table.approval).toBe("Approval");
    expect(enApprovals.table.applicant).toBe("Applicant");
    expect(enApprovals.table.status).toBe("Status");
    expect(enApprovals.table.amount).toBe("Amount");
    expect(enApprovals.table.purpose).toBe("Purpose");
    expect(enApprovals.ticketTypeLabels.expense).toBe("Expense");
    expect(enApprovals.titleFallbacks.expense).toBe("Expense approval");
    // AI 编辑注释：回款审批后端使用 canonical `customer_collection`，列表和详情标题
    // 必须直接命中正式枚举，不能继续只覆盖独立版 PRD 里的旧 `collection_followup`。
    expect(enApprovals.ticketTypeLabels.customer_collection).toBe("Customer collection");
    expect(enApprovals.titleFallbacks.customer_collection).toBe("Customer collection approval");
    expect(JSON.stringify(enApprovals)).not.toContain("{{");
    expect(frApprovals.filters.actionRequired).toBe("À traiter");
    expect(frApprovals.filters.draft).toBe("Brouillons");
    expect(frApprovals.filters.submittedByMe).toBe("Créés par moi");
    expect(frApprovals.table.approval).toBe("Approbation");
    expect(frApprovals.ticketTypeLabels.expense).toBe("Note de frais");
    expect(frApprovals.ticketTypeLabels.customer_collection).toBe("Encaissement client");
    expect(frApprovals.titleFallbacks.customer_collection).toBe(
      "Approbation d'encaissement client",
    );
    expect(JSON.stringify(frApprovals)).not.toContain("{{");
    expect(getMessagesForLocale("en-US").approval.backToApprovals).toBe("Back to approvals");
    expect(getMessagesForLocale("en-US").approval.approvalInformation).toBe("Approval information");
    expect(getMessagesForLocale("en-US").approval.voucherInformation).toBe("Voucher information");
    expect(getMessagesForLocale("en-US").approval.approvalActions).toBe("Available actions");
    expect(getMessagesForLocale("en-US").approval.approve).toBe("Approve");
    expect(getMessagesForLocale("en-US").approval.requestInfo).toBe("Request info");
    expect(getMessagesForLocale("en-US").approval.confirmActionTitle).toBe("Confirm this decision?");
    expect(getMessagesForLocale("en-US").approval.timelineActorDepartmentApprover).toBe(
      "Department approver",
    );
    expect(getMessagesForLocale("en-US").approval.timelineActorFinanceApprover).toBe(
      "Finance approver",
    );
    expect(getMessagesForLocale("en-US").approval.timelineActorOwnerApprover).toBe(
      "Owner approver",
    );
    expect(getMessagesForLocale("en-US").approval.timelineStepStatusCurrent).toBe("Pending");
    expect(getMessagesForLocale("en-US").approval.timelineStepStatusPending).toBe("Waiting");
    expect(getMessagesForLocale("en-US").approval.supportingEvidence).toBe("Supporting evidence");
    expect(getMessagesForLocale("en-US").approval.decision).toBe("Decision");
    expect(getMessagesForLocale("en-US").approval.submitDraftApproval).toBe(
      "Submit application",
    );
    expect(getMessagesForLocale("en-US").approval.saveDraft).toBe("Save draft");
    expect(getMessagesForLocale("en-US").approval.draftAmountInvalid).toBe(
      "Enter a valid amount greater than 0.",
    );
    expect(getMessagesForLocale("en-US").approval.draftSaved).toBe("Draft saved");
    expect(getMessagesForLocale("en-US").approval.deleteDraft).toBe("Delete draft");
    expect(getMessagesForLocale("en-US").routes.scaffold.approvals.title).toBe("Approvals");
    expect(getMessagesForLocale("fr-FR").routes.scaffold.approvals.title).toBe("Approbations");
    expect(getMessagesForLocale("fr-FR").approval.timelineStepStatusCurrent).toBe(
      "En attente de traitement",
    );
    expect(getMessagesForLocale("fr-FR").approval.timelineActorDepartmentApprover).toBe(
      "Responsable de département",
    );
    expect(getMessagesForLocale("fr-FR").approval.timelineActorFinanceApprover).toBe(
      "Responsable finance",
    );
    expect(getMessagesForLocale("fr-FR").approval.timelineActorOwnerApprover).toBe(
      "Dirigeant approbateur",
    );
    expect(getMessagesForLocale("fr-FR").approval.timelineStepStatusPending).toBe(
      "En attente de l'étape précédente",
    );
    expect(getMessagesForLocale("fr-FR").approval.approve).toBe("Approuver");
    expect(getMessagesForLocale("fr-FR").approval.requestInfo).toBe("Demander un complément");
    expect(getMessagesForLocale("fr-FR").approval.confirmActionTitle).toBe(
      "Confirmer cette décision ?",
    );
  });

  it("loads localized public auth copy before users sign in", () => {
    expect(getMessagesForLocale("en-US").auth.login.workEmail).toBe("Work Email");
    expect(getMessagesForLocale("fr-FR").auth.login.workEmail).toBe("E-mail professionnel");

    expect(getMessagesForLocale("en-US").auth.language.title).toBe("Language");
    expect(getMessagesForLocale("fr-FR").auth.language.title).toBe("Langue");
  });

  it("names manual reconciliation line classification as the PCG posting account", () => {
    const enTransactions = getMessagesForLocale("en-US").artifacts.transactions;
    const frTransactions = getMessagesForLocale("fr-FR").artifacts.transactions;

    // AI 编辑注释：交易详情的手工分摊抽屉选择的是 allocation line 最终过账科目，
    // 不能用泛化的 Account / Compte，让用户误解成银行账户或审批单级建议分类。
    expect(enTransactions.manualReconciliationPcg).toBe("PCG posting account");
    expect(enTransactions.manualReconciliationPcgPlaceholder).toBe(
      "Select a PCG posting account",
    );
    expect(enTransactions.manualReconciliationApplyPcgToFuture).toBe(
      "Suggest this PCG for similar vouchers",
    );
    expect(frTransactions.manualReconciliationPcg).toBe("Compte PCG de comptabilisation");
    expect(frTransactions.manualReconciliationPcgPlaceholder).toBe(
      "Sélectionner un compte PCG de comptabilisation",
    );
    expect(frTransactions.manualReconciliationApplyPcgToFuture).toBe(
      "Suggérer ce PCG pour les justificatifs similaires",
    );
  });

  it("loads localized Reconciliation workbench copy by locale", () => {
    const enReconciliation = getMessagesForLocale("en-US").artifacts.reconciliation;
    const frReconciliation = getMessagesForLocale("fr-FR").artifacts.reconciliation;

    // AI 编辑注释：独立 Reconciliation 页必须用 match/workbench 语义命名，
    // 不再沿用交易页的 Income / Expenses / Net 汇总语言。
    expect(enReconciliation.title).toBe("Reconciliation");
    expect(enReconciliation.description).toContain("approval-transaction matches");
    expect(enReconciliation.columnMatch).toBe("Match");
    expect(enReconciliation.columnApproval).toBe("Approval");
    expect(enReconciliation.columnTransaction).toBe("Transaction");
    expect(enReconciliation.openAllocation).toBe("Review allocation");
    expect(JSON.stringify(enReconciliation)).not.toContain("{{");
    expect(frReconciliation.title).toBe("Rapprochement");
    expect(frReconciliation.columnApproval).toBe("Approbation");
    expect(frReconciliation.openMatch).toBe("Revoir la correspondance");
    expect(JSON.stringify(frReconciliation)).not.toContain("{{");
  });

  it("loads localized Posting Flow copy by locale without overclaiming payment or completion", () => {
    const enPostingFlow = getMessagesForLocale("en-US").artifacts.postingFlow;
    const frPostingFlow = getMessagesForLocale("fr-FR").artifacts.postingFlow;

    // AI 编辑注释：Posting Flow 文案必须只表达后端 payload 中的账务阶段，
    // 不允许把 approved、recognition 或 report readiness 写成已付款、已到账或处理完成。
    expect(enPostingFlow.title).toBe("Posting Flow");
    expect(enPostingFlow.status.posted).toBe("Posted");
    expect(enPostingFlow.timeline.approval).toBe("Approval");
    expect(enPostingFlow.warningBoundary).toContain("backend payload");
    expect(JSON.stringify(enPostingFlow).toLowerCase()).not.toContain("paid");
    expect(JSON.stringify(enPostingFlow).toLowerCase()).not.toContain("payment completed");
    expect(frPostingFlow.title).toBe("Flux de comptabilisation");
    expect(frPostingFlow.timeline.reportReadiness).toBe("Préparation reporting");
    expect(JSON.stringify(frPostingFlow)).not.toContain("{{");
  });

  it("loads localized pending approval column copy by locale", () => {
    const enPending = getMessagesForLocale("en-US").pending;
    const frPending = getMessagesForLocale("fr-FR").pending;

    expect(enPending.table.reason).toBe("Context");
    expect(enPending.table.purpose).toBe("Purpose");
    expect(enPending.table.owner).toBe("Owner");
    expect(enPending.table.submitter).toBe("Submitter");
    expect(frPending.table.reason).toBe("Contexte");
    expect(frPending.table.purpose).toBe("Usage");
    expect(frPending.table.owner).toBe("Responsable");
    expect(frPending.table.submitter).toBe("Demandeur");
    expect(Object.prototype.hasOwnProperty.call(enPending, "submittedAt")).toBe(false);
    expect(Object.prototype.hasOwnProperty.call(frPending, "submittedAt")).toBe(false);

    // AI 编辑注释：Pending 顶部三张 summary 卡这次改成“总数 / 审批单 / 其他”口径，
    // 这里直接锁住多语言消息值，避免后续有人把它们回退成笼统的 `Pending`
    // 或“待审批事项”，导致页面第一眼又变回不够直白的统计标题。
    expect(enPending.summary.totalLabel).toBe("Total");
    expect(enPending.summary.approvalsLabel).toBe("Approval");
    expect(enPending.summary.othersLabel).toBe("Other");
    expect(frPending.summary.totalLabel).toBe("Total");
    expect(frPending.summary.approvalsLabel).toBe("Tickets d'approbation");
    expect(frPending.summary.othersLabel).toBe("Autres");
  });

  it("loads main chat task-action copy without exposing raw i18n keys", () => {
    const enTaskAction = (getMessagesForLocale("en-US") as any).mainChat.taskAction;
    const frTaskAction = (getMessagesForLocale("fr-FR") as any).mainChat.taskAction;

    expect(enTaskAction.title).toBe("Task needs attention");
    expect(frTaskAction.title).toBe("Tâche à traiter");

    for (const taskAction of [enTaskAction, frTaskAction]) {
      expect(taskAction.actionDescriptions.upload_missing_file).not.toBe(
        "mainChat.taskAction.actionDescriptions.upload_missing_file",
      );
      expect(taskAction.actionDescriptions.confirm_fields).toBeTruthy();
      expect(taskAction.actionDescriptions.mark_invalid).toBeTruthy();
      expect(taskAction.actionDescriptions.resolve_duplicate).toBeTruthy();
      expect(taskAction.actionDescriptions.contact_admin).toBeTruthy();
      expect(taskAction.reasonDescriptions.verifier_unavailable).toBeTruthy();
      expect(taskAction.fallbackActionDescription).toBeTruthy();
      expect(taskAction.fallbackReasonDescription).toBeTruthy();
    }
  });

  it("loads main chat approval submit card copy by locale", () => {
    const enApprovalSubmit = getMessagesForLocale("en-US").mainChat.approvalSubmit;
    const frApprovalSubmit = getMessagesForLocale("fr-FR").mainChat.approvalSubmit;

    // 中文注释：这个断言专门守住用户反馈的缺陷：
    // `en-US` 语言包不能再偷偷复用中文审批卡文案，否则主聊天切到英文后，
    // 提交卡标题、按钮和状态仍会显示中文，破坏当前 i18n 口径。
    expect(enApprovalSubmit.submitApproval).toBe("Submit approval");
    expect(frApprovalSubmit.submitApproval).toBe("Soumettre l'approbation");
    expect(enApprovalSubmit.ticketTypeLabels.expense_claim).toBe("Expense claim");
    expect(enApprovalSubmit.ticketTitleFallbacks.expense_claim).toBe("Expense approval");
    expect(frApprovalSubmit.ticketTypeLabels.service_purchase_request).toBe(
      "Achat de service externe",
    );
    expect(enApprovalSubmit.ticketTypeLabels.customer_collection).toBe("Customer collection");
    expect(frApprovalSubmit.ticketTitleFallbacks.customer_collection).toBe(
      "Demande d'encaissement client",
    );
    expect(enApprovalSubmit.cardStatusLabels.draft).toBe("Ready to submit");
    expect(frApprovalSubmit.cardStatusLabels.draft).toBe("En attente d'envoi");
    expect(enApprovalSubmit.accountStatusLabels.identified).toBe("Account identified");
    expect(frApprovalSubmit.accountStatusLabels.account_changed).toBe("Compte modifié");
    expect(enApprovalSubmit.resultStatusLabels.department_review).toBe("Pending department review");
    expect(enApprovalSubmit.resultStatusLabels.pending_department_head).toBe("Pending department review");
    expect(enApprovalSubmit.resultStatusLabels.pending_finance).toBe("Pending finance review");
    expect(frApprovalSubmit.resultStatusLabels.finance_review).toBe("En attente finance");
    expect(frApprovalSubmit.resultStatusLabels.pending_owner).toBe("En attente du dirigeant");
    expect(enApprovalSubmit.statusLabels.unknown).toBe("Unknown status");
    expect(enApprovalSubmit.fieldEmptyValue).toBe("To be completed");
    expect(enApprovalSubmit.evidenceFieldLabels.amount_ttc).toBe("Amount incl. tax");
    expect(enApprovalSubmit.evidenceColumnLabels.source).toBe("Evidence file");
    expect(enApprovalSubmit.evidenceDetailLabels.merchant).toBe("Merchant");
    // AI 编辑注释：这组断言守住截图里的 raw i18n key 回归；Main Chat 审批卡在
    // `en-US` 下必须拿到真实文案，不能把 `mainChat.approvalSubmit...` 直接渲染给用户。
    expect(enApprovalSubmit.evidenceFieldLabels.document_type).toBe("Voucher type");
    expect(enApprovalSubmit.evidenceFieldLabels.invoice_number).toBe("Invoice number");
    expect(enApprovalSubmit.evidenceFieldLabels.category_id).toBe("Suggested category");
    expect(enApprovalSubmit.evidenceFieldLabels.pcg_account).toBe("Suggested PCG");
    expect(enApprovalSubmit.evidenceReviewSave).toBe("Save");
    expect(enApprovalSubmit.evidenceReviewSaving).toBe("Saving...");
    expect(enApprovalSubmit.evidenceReviewError).toBe("Unable to save the review right now.");
    expect(enApprovalSubmit.evidenceReviewReasonLabels.missingAmount).toBe("Amount missing");
    expect(enApprovalSubmit.evidenceReviewReasonLabels.missingCurrency).toBe("Currency missing");
    expect(enApprovalSubmit.evidenceReviewReasonLabels.missingInvoiceDate).toBe(
      "Invoice date missing",
    );
    expect(enApprovalSubmit.evidenceReviewReasonLabels.missingSupplier).toBe(
      "Supplier / merchant missing",
    );
    expect(enApprovalSubmit.evidenceReviewReasonLabels.reviewRequired).toBe(
      "OCR result needs manual review",
    );
    expect(enApprovalSubmit.evidenceDescription).toBe(
      "Business fields processed by the model / OCR. The user is confirming the system's interpretation.",
    );
    expect(enApprovalSubmit.fieldLabels.paymentAccount).toBe("Payment account");
    expect(enApprovalSubmit.fieldLabels.customer).toBe("Customer");
    expect(enApprovalSubmit.stateDescriptions.draft).toBe("Please confirm the purpose, amount, and evidence recognition results.");
    expect(enApprovalSubmit.stateDescriptions.stale).toBeTruthy();
    expect(frApprovalSubmit.stateDescriptions.forbidden).toBeTruthy();
    expect(Object.hasOwn(enApprovalSubmit, "saveDraft")).toBe(false);
    expect(Object.hasOwn(frApprovalSubmit, "saveDraft")).toBe(false);
  });

  it("keeps invoice checker reason i18n namespace complete for every supported locale", () => {
    for (const locale of LOCALE_CODES) {
      const messages = getMessagesForLocale(locale).invoice_checker_reason;

      expect(Object.keys(messages.reasons).sort()).toEqual([...INVOICE_CHECKER_REASON_CODES].sort());
      expect(Object.keys(messages.suggestedActions).sort()).toEqual(
        [...INVOICE_CHECKER_SUGGESTED_ACTION_KEYS].sort(),
      );
      expect(messages.unknownReason.displayText).toBeTruthy();
      expect(messages.unknownReason.suggestedActionKey).toBe("manual_review");
      for (const reasonCode of INVOICE_CHECKER_REASON_CODES) {
        const reason = messages.reasons[reasonCode];
        expect(reason.displayText).toBeTruthy();
        expect(reason.i18nKey).toBe(`invoice_checker_reason.reasons.${reasonCode}.display_text`);
        expect(messages.suggestedActions[reason.suggestedActionKey]).toBeTruthy();
      }
    }
  });

  it("keeps transaction detail copy focused on linked evidence while exposing manual classification controls", () => {
    const enTransactions = getMessagesForLocale("en-US").artifacts.transactions;
    const frTransactions = getMessagesForLocale("fr-FR").artifacts.transactions;
    const enRulesDrawer = getMessagesForLocale("en-US").settings.rulesDrawer;
    const frRulesDrawer = getMessagesForLocale("fr-FR").settings.rulesDrawer;

    expect(enTransactions.reconciliationDescription).toBeTruthy();
    expect(enTransactions.reconciliation).toBe("Linked approval & evidence");
    expect(enTransactions.reconciliationStatus).toBe("Matching status");
    expect(enTransactions.reviewQueue).toBe("Linked approval");
    expect(enTransactions.linkedWorkItems).toBe("Approval anchors");
    expect(enTransactions.evidenceInvoiceBadge).toBe("INV");
    expect(enTransactions.evidenceApprovalBadge).toBe("APP");
    expect(enTransactions.viewEvidence).toBe("View");
    expect(frTransactions.reconciliationDescription).toBeTruthy();
    expect(frTransactions.reconciliation).toBe("Approbation et justificatifs liés");
    expect(frTransactions.reconciliationStatus).toBe("Statut de matching");
    expect(frTransactions.reviewQueue).toBe("Approbation liée");
    expect(frTransactions.linkedWorkItems).toBe("Repères d'approbation");
    expect(frTransactions.evidenceInvoiceBadge).toBe("FAC");
    expect(frTransactions.evidenceApprovalBadge).toBe("APP");
    expect(frTransactions.viewEvidence).toBe("Voir");
    expect(enTransactions.classificationDetail).toBeTruthy();
    expect(enTransactions.classificationNote).toBeTruthy();
    expect(enTransactions.reclassify).toBeTruthy();
    expect(enRulesDrawer.applyToFuture).toBeTruthy();
    expect(enRulesDrawer.reasoning).toBeTruthy();
    expect(frTransactions.classificationDetail).toBeTruthy();
    expect(frTransactions.classificationNote).toBeTruthy();
    expect(frTransactions.reclassify).toBeTruthy();
    expect(frRulesDrawer.applyToFuture).toBeTruthy();
    expect(frRulesDrawer.reasoning).toBeTruthy();
    expect(Object.hasOwn(enTransactions, "classificationWorkspace")).toBe(false);
    expect(Object.hasOwn(frTransactions, "classificationWorkspace")).toBe(false);
    expect(getMessagesForLocale("en-US").workspace.assistant.transactions.intro).not.toMatch(/PCG|future mapping/i);
    expect(getMessagesForLocale("fr-FR").workspace.assistant.transactions.intro).not.toMatch(/PCG|mapping/i);
    expect(Object.hasOwn(enTransactions, "reviewTimeline")).toBe(false);
    expect(Object.hasOwn(enTransactions, "reviewTimelineDescription")).toBe(false);
    expect(Object.hasOwn(frTransactions, "reviewTimeline")).toBe(false);
    expect(Object.hasOwn(frTransactions, "reviewTimelineDescription")).toBe(false);

    for (const messages of [enTransactions, frTransactions]) {
      const transactionDetailCopy = [
        messages.linkedWorkItems,
        messages.noLinkedWorkItems,
        messages.reviewQueue,
        messages.reviewQueueDescription,
        messages.reviewQueueEmpty,
        messages.reviewQueueOpen,
        messages.reconciliationDescription,
        messages.classificationDetail,
        messages.classificationNote,
      ].join(" ");

      expect(transactionDetailCopy).not.toMatch(/work item|timeline|audit|action log|history/i);
    }
  });
});
