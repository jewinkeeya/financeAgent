import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

function countOccurrences(source: string, token: string) {
  return source.split(token).length - 1;
}

describe("approval detail page source contract", () => {
  it("uses dedicated approval detail and action helpers instead of workspace demo data", () => {
    // 审批详情页真正可交互的前提，是详情读取与四个动作都接到正式 API；
    // 这个用例用源码守护把“demo view model + disabled 按钮”的旧实现锁在门外。
    const source = readProjectFile("src/app/app/approvals/[id]/page.tsx");
    const voucherHelperSource = readProjectFile("src/app/app/approvals/[id]/approval-voucher-information.ts");
    const skeletonSource = readProjectFile("src/app/app/approvals/[id]/approval-detail-skeleton.tsx");

    expect(source).toContain("fetchApprovalDetail");
    expect(source).toContain("renderApprovalDetailSkeleton(t)");
    expect(skeletonSource).toContain("SKELETON_BLOCK_CLASS_NAME");
    expect(source).toContain("const approvalDetailBasePath = isTeamsSurface ? \"/teams/approvals\" : \"/app/approvals\";");
    expect(source).toContain("const approvalsListHref = approvalDetailBasePath;");
    expect(source).toContain('t("backToApprovals")');
    expect(source).toContain("buildApprovalDetailTitle");
    expect(source).toContain("buildApprovalDetailHeaderMeta");
    expect(source).toContain("buildApprovalInformationRows");
    expect(source).toContain("buildApprovalApplicantLabel");
    expect(source).toContain("isApprovalSubmittedByCurrentUser");
    expect(source).toContain("renderVoucherInformationSection");
    expect(source).toContain("renderApprovalActionPanel");
    expect(source).toContain("renderApprovalSupplementActionPanel");
    expect(source).toContain("renderApprovalProcessProgressSection");
    expect(source).toContain("renderApprovalAuditTrailSection");
    expect(source).toContain("buildVoucherInformationRows");
    expect(voucherHelperSource).toContain("buildVoucherEvidenceRow");
    expect(source).toContain("md:grid-cols-[auto_minmax(0,1fr)_minmax(0,1.35fr)_auto]");
    expect(source).toContain("shouldShowActionPanel");
    expect(source).toContain("purpose_description");
    expect(source).toContain('t("approvalInformation")');
    expect(source).toContain('t("approvalDetails")');
    expect(source).toContain('t("voucherInformation")');
    expect(voucherHelperSource).toContain('t("voucherStatusConfirmed")');
    expect(source).toContain('t("approvalActions")');
    expect(source).toContain('t("decision")');
    expect(source).toContain("getApprovalDetailActions");
    expect(source).toContain("canCloseApprovalDetail");
    expect(source).toContain('detail.ticket.status === "draft"');
    expect(source).toContain("renderApprovalDraftActionPanel");
    expect(source).toContain("renderApprovalDraftEditableFields");
    expect(source).toContain("submitApprovalDraftTicket");
    expect(source).toContain("saveApprovalDraftTicket");
    expect(source).toContain("deleteApprovalDraftTicket");
    expect(source).toContain("pendingDraftDeletionConfirmation");
    expect(source).toContain("navigate(nextHref, { replace: true })");
    expect(source).not.toContain("const draftRedirectHref");
    expect(source).not.toContain("PageHeader");
    expect(source).not.toContain('t("ocrEvidence")');
    expect(source).not.toContain('t("workflowContext")');
    expect(source).not.toContain('t("ruleHits")');
    expect(source).not.toContain('t("decisionComment")');
    expect(source).not.toContain("shouldShowReviewChecks");
    expect(source).toContain("approveApprovalTicket");
    expect(source).toContain("rejectApprovalTicket");
    expect(source).toContain("returnApprovalTicket");
    expect(source).toContain("supplementApprovalTicket");
    expect(source).toContain("closeApprovalTicket");
    expect(source).toContain("uploadSourceFile");
    expect(source).toContain("validateUploadFile");
    expect(source).not.toContain('handleAction("approve")');
    expect(source).not.toContain('handleAction("reject")');
    expect(source).not.toContain('handleAction("return")');
    expect(source).not.toContain("workspace-demo-data");
  });

  it("keeps voucher rows to voucher evidence, removes duplicate back navigation, and renders a real timeline", () => {
    const source = readProjectFile("src/app/app/approvals/[id]/page.tsx");
    const helperSource = readProjectFile("src/lib/approval-detail-timeline.ts");
    const sectionsSource = readProjectFile("src/app/app/approvals/[id]/approval-timeline-sections.tsx");

    expect(source).not.toContain("buildVoucherPurposeRows");
    expect(source).not.toContain('key: "purpose-description"');
    expect(countOccurrences(source, "approvalsListHref")).toBeGreaterThanOrEqual(3);
    expect(sectionsSource).toContain("buildApprovalProgressSteps");
    expect(sectionsSource).toContain('from "@/lib/approval-detail-timeline"');
    expect(sectionsSource).toContain("renderApprovalProgressStep");
    expect(sectionsSource).toContain("step.actor ? (");
    expect(sectionsSource).toContain('aria-current={step.status === "current" ? "step" : undefined}');
    expect(sectionsSource).toContain("step.meta ? (");
    expect(sectionsSource).toContain('className="sr-only"');
    expect(sectionsSource).toContain("timeline-progress-track");
    expect(sectionsSource).toContain("timeline-progress-line");
    expect(sectionsSource).toContain('justifyContent: steps.length === 1 ? "start"');
    expect(sectionsSource).toContain('isSingleStep ? "items-start" : "items-center"');
    expect(sectionsSource).toContain("buildApprovalAuditTrailItems");
    expect(helperSource).toContain('t("timelineStepSubmitted")');
    expect(helperSource).toContain('t("timelineStepFinanceReview")');
    expect(helperSource).toContain('status !== "completed" && status !== "terminal"');
    expect(helperSource).not.toContain('t("timelineActorDepartmentApprover")');
    expect(source).not.toContain("buildApprovalAttentionItems");
    expect(source).not.toContain("shouldShowReviewNotes");
    expect(source).not.toContain('t("attentionPoints")');
    expect(source).not.toContain('t("supportingEvidence")');
    expect(source).not.toContain("String(steps.length)");
  });

  it("renders approval risk tags as labels on voucher evidence instead of system voucher rows", () => {
    // AI 编辑注释：审批详情里的 Voucher information 是按“文件”扫读的列表。
    // 风险命中属于该凭证的决策标签，不能再被渲染成额外 SYS 行，避免用户误以为多了一条凭证数据。
    const source = readProjectFile("src/app/app/approvals/[id]/page.tsx");
    const helperSource = readProjectFile("src/app/app/approvals/[id]/approval-voucher-information.ts");

    expect(helperSource).toContain("tagLabels: buildVoucherRiskTagLabels");
    expect(helperSource).toContain('ruleHit.rule_code.startsWith("risk_tag:")');
    expect(source).toContain("row.tagLabels.map");
    expect(source).toContain('from "./approval-voucher-information"');
    expect(source).not.toContain("function buildVoucherRuleRow");
    expect(source).not.toContain('iconLabel: "SYS"');
    expect(source).not.toContain("key: `rule:${ruleHit.id}`");
  });

  it("renders voucher evidence action as a link to invoice detail", () => {
    const source = readProjectFile("src/app/app/approvals/[id]/page.tsx");
    const helperSource = readProjectFile("src/app/app/approvals/[id]/approval-voucher-information.ts");

    expect(helperSource).toContain("buildVoucherInvoiceDetailHref");
    expect(helperSource).toContain('from "@/lib/invoice-detail-navigation"');
    expect(helperSource).toContain("buildInvoiceDetailRoute");
    expect(helperSource).toContain("readString(item.invoice_id)");
    expect(helperSource).toContain("voucherDetailHref");
    expect(helperSource).toContain('kind: "approvals"');
    expect(helperSource).toContain("returnTo: approvalDetailHref");
    expect(source).toContain("row.voucherDetailHref ? (");
    expect(source).toContain("Button asChild");
    expect(source).toContain("to={row.voucherDetailHref}");
    expect(source).toContain('t("voucherViewAction")');
  });

  it("lets applicants edit draft amount and purpose before saving or submitting", () => {
    const source = readProjectFile("src/app/app/approvals/[id]/page.tsx");

    expect(source).toContain("const [draftAmountInput, setDraftAmountInput]");
    expect(source).toContain("const [draftPurposeInput, setDraftPurposeInput]");
    expect(source).toContain("buildDraftEditPayload");
    expect(source).toContain("parseDraftAmountMinor");
    expect(source).toContain('t("draftAmountInvalid")');
    expect(source).toContain('t("saveDraft")');
    expect(source).toContain('t("draftSaved")');
    expect(source).toContain("amount_minor: amountMinor");
    expect(source).toContain("purpose_description: purposeInput.trim()");
  });

  it("lets applicants resubmit or close returned approvals with new materials", () => {
    const source = readProjectFile("src/app/app/approvals/[id]/page.tsx");
    const supplementSource = readProjectFile("src/app/app/approvals/[id]/approval-supplement-actions.tsx");
    const apiSource = readProjectFile("src/lib/approval-api.ts");

    expect(source).toContain("isApplicantEditableApproval");
    expect(source).toContain("shouldShowSupplementPanel");
    expect(source).toContain("handleSupplementUploadFiles");
    expect(source).toContain("handleSupplementResubmit");
    expect(source).toContain("supplementUploadedFiles");
    expect(source).toContain("pendingSupplementCloseConfirmation");
    expect(source).toContain('detail.ticket.status === "pending_supplemental"');
    expect(source).toContain('detail.ticket.current_node === "applicant_supplement"');
    expect(source).toContain("renderApprovalDraftEditableFields");
    expect(source).toContain("renderApprovalSupplementActionPanel");
    expect(supplementSource).toContain("buildSupplementItems");
    expect(supplementSource).toContain('t("uploadInvoiceAndMaterials")');
    expect(supplementSource).toContain('t("resubmitApproval")');
    expect(supplementSource).toContain('t("closeReturnedApproval")');
    expect(apiSource).toContain("buildApprovalSupplementPath");
    expect(apiSource).toContain("ApprovalSupplementRequestContract");
  });

  it("keeps voucher evidence summary on business-readable European invoice fields", () => {
    // 中文注释：审批详情是做决策的页面，凭证摘要不能只显示 Merchant/TTC 或内部 UUID。
    // 这里用源码契约守护发票号、单据类型、供应商税号等字段进入摘要构造逻辑。
    const source = readProjectFile("src/app/app/approvals/[id]/approval-voucher-information.ts");
    const approvalMessages = readProjectFile("src/i18n/messages/en/approval.ts");

    expect(source).toContain("readString(item.invoice_number)");
    expect(source).toContain("readString(item.supplier_tva_no)");
    expect(source).toContain("readString(item.supplier_siren)");
    expect(source).toContain('t("voucherMerchantLabel")');
    expect(source).toContain('t("voucherTaxIncludedLabel")');
    expect(source).toContain("businessReference");
    expect(approvalMessages).toContain('voucherMerchantLabel: "Supplier / merchant"');
    expect(approvalMessages).toContain('voucherTaxIncludedLabel: "Amount incl. tax"');
  });

  it("renders action panel before process progress and audit trail in both detail and skeleton states", () => {
    // 中文注释：审批详情页的决策区需要紧贴凭证上下文，随后才展示当前进度和完整审计记录。
    // 这里同时守护真实内容和加载骨架的版块顺序，避免后续只改其中一处造成视觉跳动。
    const source = readProjectFile("src/app/app/approvals/[id]/page.tsx");
    const skeletonSource = readProjectFile("src/app/app/approvals/[id]/approval-detail-skeleton.tsx");
    const detailRenderSource = source.slice(0, source.indexOf("function ApprovalDetailHeader"));

    expect(detailRenderSource.indexOf("renderVoucherInformationSection({")).toBeGreaterThan(-1);
    expect(detailRenderSource.indexOf("? renderApprovalSupplementActionPanel({")).toBeGreaterThan(-1);
    expect(detailRenderSource.indexOf("? renderApprovalActionPanel({")).toBeGreaterThan(-1);
    expect(detailRenderSource.indexOf("renderApprovalProcessProgressSection({ applicantLabel, detail, locale, t })")).toBeGreaterThan(-1);
    expect(detailRenderSource.indexOf("renderApprovalAuditTrailSection({ applicantLabel, detail, locale, t })")).toBeGreaterThan(-1);
    expect(detailRenderSource.indexOf("renderVoucherInformationSection({")).toBeLessThan(
      detailRenderSource.indexOf("? renderApprovalSupplementActionPanel({"),
    );
    expect(detailRenderSource.indexOf("? renderApprovalSupplementActionPanel({")).toBeLessThan(
      detailRenderSource.indexOf("? renderApprovalActionPanel({"),
    );
    expect(detailRenderSource.indexOf("? renderApprovalActionPanel({")).toBeLessThan(
      detailRenderSource.indexOf("renderApprovalProcessProgressSection({ applicantLabel, detail, locale, t })"),
    );
    expect(detailRenderSource.indexOf("renderApprovalProcessProgressSection({ applicantLabel, detail, locale, t })")).toBeLessThan(
      detailRenderSource.indexOf("renderApprovalAuditTrailSection({ applicantLabel, detail, locale, t })"),
    );

    expect(skeletonSource.indexOf('{t("voucherInformation")}')).toBeGreaterThan(-1);
    expect(skeletonSource.indexOf('{t("approvalActions")}')).toBeGreaterThan(-1);
    expect(skeletonSource.indexOf('{t("processProgress")}')).toBeGreaterThan(-1);
    expect(skeletonSource.indexOf('{t("auditTrail")}')).toBeGreaterThan(-1);
    expect(skeletonSource.indexOf('{t("voucherInformation")}')).toBeLessThan(
      skeletonSource.indexOf('{t("approvalActions")}'),
    );
    expect(skeletonSource.indexOf('{t("approvalActions")}')).toBeLessThan(
      skeletonSource.indexOf('{t("processProgress")}'),
    );
    expect(skeletonSource.indexOf('{t("processProgress")}')).toBeLessThan(
      skeletonSource.indexOf('{t("auditTrail")}'),
    );
  });

  it("uses an in-app confirmation dialog for approval actions instead of window.confirm", () => {
    // 中文注释：审批详情页的二次确认必须留在产品自己的 UI 体系内，
    // 这样视觉、文案和后续交互才能与 Web/Desktop 保持一致，不能再退回浏览器原生确认框。
    const source = readProjectFile("src/app/app/approvals/[id]/page.tsx");

    expect(source).toContain("ConfirmationDialog");
    expect(source).toContain("pendingConfirmationActionId");
    expect(source).toContain('t("confirmActionTitle"');
    expect(source).toContain('t("confirmActionDescription")');
    expect(source).not.toContain("window.confirm(");
  });

  it("uses comment and return target selector for the return action", () => {
    // 中文注释：Return 不再展示旧的 Request info / Missing fields 输入。
    // 退回原因统一写在通用评论框，目标节点通过下拉框进入后端契约。
    const source = readProjectFile("src/app/app/approvals/[id]/page.tsx");

    expect(source).toContain("const [returnTargetNode, setReturnTargetNode]");
    expect(source).toContain("return_target_node: returnTargetNode");
    expect(source).toContain('t("returnTo")');
    expect(source).toContain("setError(t(\"returnCommentRequired\"))");
    expect(source).not.toContain("activeAction?.requiresMissingFields ? (");
    expect(source).not.toContain(
      "const hasSupplementAction = approvalActions.some((action) => action.requiresMissingFields);",
    );
    expect(source).not.toContain("if (action.requiresMissingFields) {");
  });
});
