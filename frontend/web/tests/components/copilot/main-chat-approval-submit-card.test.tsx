import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import {
  MainChatApprovalSubmitCard,
  MainChatApprovalSubmitCardController,
  type MainChatApprovalSubmitCardCopy,
} from "../../../src/components/copilot/main-chat-approval-submit-card";
import { invoiceCheckerReasonMessagesEn } from "../../../src/i18n/messages/invoice-checker-reason";
import type { MainChatApprovalSubmitEntry } from "../../../src/lib/main-chat-approval-submit-card";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

const COPY: MainChatApprovalSubmitCardCopy = {
  accountStatusFallback: "账户标签",
  accountStatusLabels: {
    account_changed: "账户变化",
    identified: "已识别",
    missing: "账户缺失",
    pending: "账户待核验",
    unknown: "账户需核验",
    unverified: "账户需核验",
    verified: "已核验",
  },
  cancel: "取消",
  confirmSubmit: "确认提交",
  confirmTitle: "确认提交这张审批单？",
  cardStatusLabels: {
    draft: "草稿已自动保存，待提交",
    forbidden: "无权限",
    ocr_failed: "OCR 失败",
    ocr_pending: "OCR 处理中",
    ocr_pending_confirmation: "需核实",
    stale: "草稿已更新",
    submit_failed: "提交失败",
    submitted: "已提交",
  },
  descriptionLabels: {
    customer_collection: "用途 / 说明",
    expense_claim: "报销事由 / 用途说明",
    service_purchase_request: "用途 / 说明",
  },
  detailLink: "查看审批详情",
  duplicateNoticeDescription: "这张凭证已包含在已有审批单中，系统不会重复创建报销申请。",
  duplicateNoticeTitle: "凭证已关联到已提交审批单",
  duplicateSummaryLabels: {
    amount: "总金额",
    applicant: "申请人",
    evidenceCount: "凭证数量",
    status: "审批单状态",
    uploadedFile: "本次上传凭证",
  },
  evidenceColumnLabels: {
    fields: "凭证信息",
    source: "凭证文件",
    status: "状态",
  },
  evidenceDetailLabels: {
    amount: "金额",
    date: "日期",
    merchant: "商户",
    name: "名称",
    type: "类型",
  },
  evidenceFieldLabels: {
    amount_ttc: "含税金额",
    confirmation_status: "确认状态",
    currency: "币种",
    category_id: "建议分类",
    document_type: "凭证类型",
    invoice_date: "日期",
    invoice_number: "发票号码",
    pcg_account: "建议 PCG",
    supplier_name: "商户 / 供应商",
    verification_status: "校验状态",
  },
  evidenceReviewActionsTitle: "允许动作",
  evidenceReviewClose: "关闭",
  evidenceReviewDescription: "核对 OCR 识别出的关键字段；保存后金额会重新计算。",
  evidenceReviewEmpty: "暂无",
  evidenceReviewFieldsTitle: "识别值",
  evidenceReviewOpen: "Review",
  evidenceReviewSave: "Save",
  evidenceReviewSaving: "Saving...",
  evidenceReviewError: "Review 保存失败，请稍后重试。",
  evidenceReviewRisksTitle: "需要 Review 的原因",
  evidenceReviewReasonLabels: {
    missingAmount: "缺少金额",
    missingCurrency: "缺少币种",
    missingInvoiceDate: "缺少发票日期",
    missingSupplier: "缺少商户 / 供应商",
    reviewRequired: "OCR 结果需要人工核实",
  },
  invoiceCheckerReason: invoiceCheckerReasonMessagesEn,
  evidenceReviewTitle: "Review OCR fields",
  evidenceDescription: "模型 / OCR 已处理后的业务字段，用户确认的是系统理解结果。",
  evidenceTitle: "凭证处理结果",
  fieldEmptyValue: "待补充",
  fieldLabels: {
    amount: "金额",
    applicant: "申请人",
    customer: "客户",
    expectedPaymentDate: "期望付款时间",
    expenseDate: "费用发生时间",
    paymentAccount: "打款账户",
    supplier: "供应商",
  },
  locateOriginalCard: "定位到原审批卡",
  noSubmitAction: "后端暂未返回可提交动作，请先完成必要核实。",
  riskIntro: "系统检查提示这些风险或缺失项，请确认后再提交。",
  resultStatusLabels: {
    accepted: "已受理",
    department_review: "待部门负责人审批",
    finance_review: "待财务审批",
    owner_review: "待老板审批",
    pending_finance: "待财务审批",
    pending_department_head: "待部门负责人审批",
    pending_owner: "待负责人审批",
  },
  stateDescriptions: {
    draft: "请确认用途、金额和凭证识别结果。",
    forbidden: "当前账号无权提交这张草稿。",
    ocr_failed: "凭证需要 Review，补齐关键字段后仍可提交审批。",
    ocr_pending: "凭证仍在处理中。",
    ocr_pending_confirmation: "凭证字段仍需人工核实。",
    stale: "已有更新版本的草稿，请刷新后再提交。",
    submit_failed: "后端未接受本次提交。",
    submitted: "这张审批单已提交，当前不可重复提交。",
  },
  statusLabels: {
    confirmed: "已确认",
    failed: "失败",
    hint: "Review",
    needs_review: "Review",
    pending: "待处理",
    processing: "处理中",
    recognized: "已识别",
    unknown: "未知状态",
  },
  submitApproval: "提交审批",
  submitting: "提交中...",
  ticketTitleFallbacks: {
    customer_collection: "回款审批单",
    expense_claim: "报销审批单",
    service_purchase_request: "外部服务购买审批单",
  },
  ticketTypeLabels: {
    customer_collection: "回款申请",
    expense_claim: "报销申请",
    service_purchase_request: "外部服务购买申请",
  },
};

function buildEntry(overrides: Partial<MainChatApprovalSubmitEntry> = {}): MainChatApprovalSubmitEntry {
  return {
    accountStatus: "identified",
    approvalCurrentNode: null,
    approvalStatus: null,
    anchorMessageId: "assistant-1",
    amountInputValue: "128.40",
    amountMinor: 12840,
    canonicalHydrationStatus: "snapshot",
    cardStatus: "draft",
    currency: "EUR",
    description: "Client visit train ticket.",
    evidenceRows: [
      {
        allowedActions: [],
        extractedFields: ["Merchant: SNCF", "Amount: EUR 128.40", "Date: 2026-03-18", "Type: Travel"],
        id: "evidence-1",
        riskReasons: ["Duplicate check clear"],
        sourceName: "receipt.jpg",
        status: "recognized",
        statusLabel: null,
      },
    ],
    missingFields: [],
    paymentAccount: "FR76 3000 6000 0112 3456 7890 189",
    riskReasons: [],
    submitAction: {
      method: "POST",
      path: "/api/approvals/drafts/approval_draft_expense_1/submit",
      payload: { ticket_id: "approval_draft_expense_1", ticket_version: 3 },
    },
    ticketId: "approval_draft_expense_1",
    ticketTitle: "March expense claim",
    ticketType: "expense_claim",
    ticketVersion: 3,
    topFields: [
      { key: "applicant", value: "Alex Martin" },
      { key: "amount", value: "EUR 128.40" },
      { key: "expenseDate", value: "2026-03-18" },
      { key: "paymentAccount", value: "FR76 3000 6000 0112 3456 7890 189" },
    ],
    ...overrides,
  };
}

describe("MainChatApprovalSubmitCard", () => {
  it("renders the expense default state with one primary submit action", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Updated client visit purpose.",
        entry: buildEntry(),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    expect(html).toContain("March expense claim");
    expect(html).toContain("style=\"font-weight:800\"");
    expect(html).toContain("max-w-[980px]");
    expect(html).not.toContain("shadow-[0_22px_55px");
    expect(html).not.toContain("bg-[color:var(--surface)] px-4 py-3 sm:flex-row");
    expect(html).toContain("凭证处理结果");
    expect(html).toContain("模型 / OCR 已处理后的业务字段，用户确认的是系统理解结果。");
    expect(html).toContain("报销事由 / 用途说明");
    expect(html).toContain("Updated client visit purpose.");
    expect(html).toContain("resize-y rounded-[12px]");
    expect(html).toContain("border-radius:12px");
    expect(html).not.toContain("resize-y rounded-[8px]");
    expect(html).not.toContain("resize-y rounded-control");
    // AI 编辑注释：默认态也要遵守新的金额字段规范，
    // 即标签上展示币种、输入框中的数字保持左对齐且固定为 800 字重，
    // 避免不同数据分支渲染出两套金额视觉。
    expect(html).toContain("金额（EUR）");
    expect(html).toContain("style=\"font-size:14px;font-weight:800;text-align:left\"");
    expect(html).not.toContain("费用发生时间");
    expect(html).not.toContain("打款账户");
    expect(html).not.toContain("FR76 3000 6000 0112 3456 7890 189");
    expect(html).not.toContain("text-[color:var(--muted)]");
    expect(html).toContain("已识别");
    expect(html).not.toContain(": identified");
    expect(html).toContain("草稿已自动保存，待提交");
    expect(html).not.toContain(">draft<");
    expect(html).not.toContain("保存草稿");
    expect(html).toContain("提交审批");
    expect(html).toContain("min-h-11 min-w-[160px] rounded-[12px] px-5 text-[14px] font-bold text-white");
    // AI 编辑注释：主提交按钮必须把 14px/20px 固定在卡片自身样式里，
    // 不能只依赖共享 Button 的默认字号，否则宿主样式一覆盖就会比表单正文更大。
    expect(html).toContain(
      "background-color:var(--ink);border-color:var(--ink);border-radius:12px;color:#fff;font-size:14px;line-height:20px",
    );
    // 草稿已自动保存状态和凭证状态 badge 都是只读状态标识，不应被宿主字号放大成“像按钮”的尺寸。
    expect((html.match(/font-size:13px;line-height:18px/g) ?? []).length).toBe(2);
    expect(html).not.toContain("min-h-12 min-w-[220px] rounded-[8px] px-6 text-[15px] text-white");
    expect(html).toContain("text-white");
    expect(html).toContain("color:#fff");
    expect(html).not.toContain("供应商");
    expect(html).not.toContain("确认提交");
  });

  it("uses prototype title and required expense fields when backend omits optional display values", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        applicantDisplayName: "Maik Bollig",
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "我要报销",
        entry: buildEntry({
          accountStatus: null,
          amountInputValue: "185.00",
          amountMinor: 18500,
          paymentAccount: null,
          ticketId: "approval_1971082e237a63ea03868ed6",
          ticketTitle: "approval_1971082e237a63ea03868ed6",
          topFields: [
            { key: "amount", value: "EUR 185.00" },
            { key: "expenseDate", value: "2018-10-15T16:00:00Z" },
          ],
        }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    expect(html).toContain("报销审批单");
    expect(html).toContain("请确认用途、金额和凭证识别结果。");
    expect(html).toContain("申请人");
    expect(html).toContain("Maik Bollig");
    expect(html).toContain("bg-[color:var(--surface)]");
    expect(html).toContain("aria-readonly=\"true\"");
    // AI 编辑注释：这次金额字段的视觉要求改成“标签承载币种、输入框只放数字”。
    // 这里固定断言 `金额（EUR）`，防止组件继续把币种渲染成输入框里的独立前缀块，
    // 也避免后续样式回退后又把币种和金额拆成两段居中信息。
    expect(html).toContain("金额（EUR）");
    expect(html).not.toContain("费用发生时间");
    expect(html).not.toContain("2018-10-15T16:00:00Z");
    expect(html).toContain("name=\"approval-amount\"");
    // AI 编辑注释：用户要求金额数字与申请人名称保持同级加粗，并从左侧开始扫描。
    // 因此测试同时锁定 font-size / font-weight / text-align 三个内联兜底样式，
    // 防止宿主样式覆盖 Tailwind class 后又回到非加粗或居中输入。
    expect(html).toContain("style=\"font-size:14px;font-weight:800;text-align:left\"");
    expect(html).toContain("value=\"185.00\"");
    expect(html).not.toContain("text-center");
    expect(html).toContain("text-left");
    expect(html).not.toContain("打款账户");
    expect(html).not.toContain("approval_1971082e237a63ea03868ed6");
  });

  it("renders the customer collection card with customer context only", () => {
    // AI 编辑注释：回款卡的第三个顶层字段必须是客户。
    // 这里同时守住不展示供应商、公司收款账户等 P05-A 默认态排除字段。
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        applicantDisplayName: "Taylor Sales",
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "April customer collection follow-up.",
        entry: buildEntry({
          amountInputValue: "1200.00",
          amountMinor: 120000,
          evidenceRows: [
            {
              allowedActions: [],
              amountDisplay: "1200 EUR",
              dateLabel: "2026-04-28",
              extractedFields: ["customer_name: Acme Retail", "bank_reference: BNK-20260428-001"],
              fileName: "customer-remittance.pdf",
              fileType: "PDF",
              id: "collection-evidence-1",
              merchantName: "Acme Retail",
              riskReasons: [],
              sourceName: "customer-remittance.pdf",
              status: "recognized",
              statusLabel: null,
              typeLabel: "customer receipt",
            },
          ],
          paymentAccount: "Company IBAN FR76 **** 0189",
          ticketId: "approval_collection_draft_1",
          ticketTitle: "approval_collection_draft_1",
          ticketType: "customer_collection",
          topFields: [
            { key: "applicant", value: "Taylor Sales" },
            { key: "amount", value: "EUR 1,200.00" },
            { key: "customer", value: "Acme Retail" },
          ],
        }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    expect(html).toContain("回款审批单");
    expect(html).toContain("客户");
    expect(html).toContain("Acme Retail");
    expect(html).toContain("用途 / 说明");
    expect(html).toContain("April customer collection follow-up.");
    expect(html).toContain("customer-remittance.pdf");
    expect(html).toContain("1200 EUR");
    expect(html).toContain("2026-04-28");
    expect(html).not.toContain("供应商");
    expect(html).not.toContain("打款账户");
    expect(html).not.toContain("Company IBAN");
  });

  it("renders voucher processing results as a compact file-led list row with file type icon", () => {
    const structuredEvidenceRow = {
      allowedActions: [],
      amountDisplay: "EUR 185.00",
      categoryId: "meals_reception",
      dateLabel: "2018-10-16",
      extractedFields: ["amount_ttc: 185 EUR", "invoice_date: 2018-10-16"],
      fileName: "invoce Maik Bollig-1.pdf",
      fileType: "PDF",
      id: "file_invoice_confirmed_1",
      merchantName: "Maik Bollig Restaurant",
      pcgAccount: "6257",
      riskReasons: [],
      sourceName: "invoce Maik Bollig-1.pdf",
      status: "recognized",
      statusLabel: "已识别",
      typeLabel: "餐饮发票",
    } as unknown as MainChatApprovalSubmitEntry["evidenceRows"][number];
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        applicantDisplayName: "yanyao ji",
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "我要报销一下",
        entry: buildEntry({
          amountInputValue: "185.00",
          amountMinor: 18500,
          evidenceRows: [structuredEvidenceRow],
          ticketTitle: "approval_1971082e237a63ea03868ed6",
          topFields: [{ key: "amount", value: "EUR 185.00" }],
        }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    expect(html).toContain("md:grid-cols-[auto_minmax(0,1fr)_minmax(0,1.2fr)_auto]");
    expect(html).toContain("invoce Maik Bollig-1.pdf");
    expect(html).toContain("aria-label=\"PDF 凭证\"");
    expect(html).not.toContain("OCR 已处理 · 可信字段已确认");
    expect(html).not.toContain("可信字段已确认");
    expect(html).toContain("EUR 185.00");
    expect(html).toContain("2018-10-16");
    expect(html).toContain("建议分类 meals_reception");
    expect(html).toContain("建议 PCG 6257");
    expect(html).not.toContain("名称 invoce Maik Bollig-1.pdf");
    expect(html).not.toContain("金额 EUR 185.00");
    expect(html).not.toContain("Maik Bollig Restaurant");
    expect(html).not.toContain("商户");
    expect(html).not.toContain("餐饮发票");
    expect(html).not.toContain("类型");
    expect(html).toContain(">PDF<");
    expect(html).toContain("已识别");
    expect(html).not.toContain("file_invoice_confirmed_1");
  });

  it("keeps only amount and date when merchant or type metadata exists", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        applicantDisplayName: "yanyao ji",
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "我要报销一下",
        entry: buildEntry({
          amountInputValue: "1800.0",
          amountMinor: 180000,
          evidenceRows: [
            {
              allowedActions: [],
              amountDisplay: "1800.0 EUR",
              dateLabel: "2018-11-01",
              extractedFields: [],
              fileName: "invoice A & MT Anlagen & Maschinen Technology.pdf",
              fileType: "PDF",
              id: "file_invoice_missing_merchant_1",
              riskReasons: [],
              sourceName: "invoice A & MT Anlagen & Maschinen Technology.pdf",
              status: "recognized",
              statusLabel: "已识别",
              typeLabel: "餐饮发票",
            },
          ],
          ticketTitle: "approval_draft:1971082e237a63ea03868ed6",
          topFields: [{ key: "amount", value: "1800.0 EUR" }],
        }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    expect(html).toContain("invoice A &amp; MT Anlagen &amp; Maschinen Technology.pdf");
    expect(html).toContain("1800.0 EUR");
    expect(html).not.toContain("商户 待补充");
    expect(html).toContain("2018-11-01");
    expect(html).not.toContain("类型 餐饮发票");
    expect(html).not.toContain("餐饮发票");
    expect(html).toContain("已识别");
  });

  it("uses fallback copy for unknown backend evidence status codes", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Client visit train ticket.",
        entry: buildEntry({
          evidenceRows: [
            {
              allowedActions: [],
              extractedFields: ["Amount: EUR 128.40"],
              id: "evidence-unknown-status",
              riskReasons: [],
              sourceName: "receipt.jpg",
              status: "unknown",
              statusLabel: null,
            },
          ],
        }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    expect(html).toContain("未知状态");
    expect(html).not.toContain("pending_confirmation");
  });

  it("renders needs-review evidence as a review action and opens the review dialog", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Client visit train ticket.",
        entry: buildEntry({
          cardStatus: "ocr_pending_confirmation",
          evidenceRows: [
            {
              allowedActions: ["open_pending"],
              extractedFields: ["supplier_name: ACME SAS", "invoice_date: 2019-08-05"],
              id: "file_invoice_pending_1",
              categoryId: "telecom_internet",
              dateLabel: "2019-08-05",
              merchantName: "ACME SAS",
              pcgAccount: "626",
              riskReasons: ["ocr_evidence_pending_confirmation"],
              sourceName: "file_invoice_pending_1",
              status: "needs_review",
              statusLabel: null,
            },
          ],
          missingFields: ["ocr_evidence"],
          submitAction: null,
        }),
        initialReviewEvidenceRowId: "file_invoice_pending_1",
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    expect(html).toContain("Review");
    expect(html).toContain("Review OCR fields");
    expect(html).toContain("凭证文件");
    expect(html).toContain("凭证信息");
    expect(html).toContain("状态");
    expect(html).toContain("商户 / 供应商");
    expect(html).toContain("value=\"ACME SAS\"");
    expect(html).toContain("日期");
    expect(html).toContain("value=\"2019-08-05\"");
    expect(html).toContain("建议分类");
    expect(html).toContain("value=\"telecom_internet\"");
    expect(html).toContain("建议 PCG");
    expect(html).toContain("value=\"626\"");
    expect(html).not.toContain("supplier_name: ACME SAS");
    expect(html).not.toContain("invoice_date: 2019-08-05");
    expect(html).toContain("需要 Review 的原因");
    expect(html).toContain("缺少金额");
    expect(html).toContain("缺少币种");
    expect(html).not.toContain("ocr_evidence_pending_confirmation");
    expect(html).not.toContain("允许动作");
    expect(html).not.toContain("open_pending");
    expect(html).toContain("Save");
    expect(html).toContain("凭证字段仍需人工核实。");
  });

  it("renders failed evidence as a review action", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Failed OCR evidence.",
        entry: buildEntry({
          cardStatus: "ocr_pending_confirmation",
          evidenceRows: [
            {
              allowedActions: [],
              extractedFields: [],
              id: "file_invoice_fail_1",
              riskReasons: ["ocr_evidence_failed"],
              sourceName: "file_invoice_fail_1",
              status: "needs_review",
              statusLabel: null,
            },
          ],
          missingFields: [],
          submitAction: {
            method: "POST",
            path: "/api/approvals/drafts/approval_draft_fail_1/submit",
            payload: { ticket_version: 1 },
          },
        }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    expect(html).toContain("Review");
    expect(html).toContain("缺少金额");
    expect(html).toContain("缺少发票日期");
    expect(html).not.toContain("ocr_evidence_failed");
  });

  it("renders checker reason copy consistently in the evidence row and review dialog", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Failed OCR evidence.",
        entry: buildEntry({
          cardStatus: "ocr_pending_confirmation",
          evidenceRows: [
            {
              allowedActions: [],
              amountTtc: 12,
              currency: "EUR",
              dateLabel: "2026-04-26",
              extractedFields: [],
              id: "file_invoice_reason_1",
              merchantName: "ACME SAS",
              riskReasons: ["AMOUNT_INCONSISTENCY_FAIL", "ocr_evidence_failed"],
              sourceName: "file_invoice_reason_1",
              status: "needs_review",
              statusLabel: null,
            },
          ],
          missingFields: [],
          submitAction: null,
        }),
        initialReviewEvidenceRowId: "file_invoice_reason_1",
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    const renderedReason = "The voucher amounts do not reconcile. - Review the voucher manually.";
    expect((html.match(new RegExp(renderedReason.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "g")) ?? []).length).toBe(2);
    expect(html).not.toContain("AMOUNT_INCONSISTENCY_FAIL");
    expect(html).not.toContain("ocr_evidence_failed");
  });

  it("keeps submit enabled when reviewed evidence is still shown as a review row", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Reviewed OCR evidence.",
        entry: buildEntry({
          cardStatus: "ocr_pending_confirmation",
          evidenceRows: [
            {
              allowedActions: [],
              amountTtc: 12,
              currency: "USD",
              dateLabel: "2020-09-01",
              extractedFields: [],
              id: "file_invoice_reviewed_1",
              merchantName: "redo",
              riskReasons: ["ocr_evidence_failed"],
              sourceName: "file_invoice_reviewed_1",
              status: "needs_review",
              statusLabel: null,
            },
          ],
          missingFields: [],
          submitAction: {
            method: "POST",
            path: "/api/approvals/drafts/approval_draft_reviewed_1/submit",
            payload: { ticket_version: 2 },
          },
        }),
        initialReviewEvidenceRowId: "file_invoice_reviewed_1",
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    expect(html).not.toContain("OCR 结果需要人工核实");
    expect(html).not.toContain("需要 Review 的原因");
    expect(html).toContain(
      "background-color:var(--warning-soft);border-color:var(--warning-soft);border-radius:var(--radius-pill);color:var(--warning-foreground);font-size:13px;line-height:18px",
    );
    expect(html).toContain("提交审批");
    expect(html).not.toContain("disabled=\"\"");
  });

  it("renders processing evidence as disabled submit state without review dialog", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Payment request while OCR is running.",
        entry: buildEntry({
          cardStatus: "ocr_pending",
          evidenceRows: [
            {
              allowedActions: [],
              extractedFields: [],
              id: "file_invoice_processing_1",
              riskReasons: ["ocr_evidence_missing_ocr_result"],
              sourceName: "file_invoice_processing_1",
              status: "processing",
              statusLabel: null,
            },
          ],
          missingFields: ["ocr_evidence"],
          submitAction: null,
        }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    // AI 编辑注释：OCR 处理中属于当前草稿的阻断原因，不是审批单跳到了新的业务状态。
    // 右上角 badge 继续保持“草稿已自动保存，待提交”，处理中原因在标题下方正文提示和凭证行状态里表达。
    expect(html).toContain("草稿已自动保存，待提交");
    expect(html).toContain("处理中");
    expect(html).toContain("凭证仍在处理中。");
    expect(html).toContain("border-warning-soft bg-warning-soft text-warning-foreground");
    expect(html).not.toContain("text-muted min-w-[92px]");
    expect(html).not.toContain("ocr_evidence_missing_ocr_result");
    expect(html).toContain("disabled");
    expect(html).not.toContain("Review OCR fields");
  });

  it("renders the service purchase supplier field and risk confirmation area", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: true,
        copy: COPY,
        descriptionValue: "Cloud support retainer.",
        entry: buildEntry({
          missingFields: ["signed contract"],
          riskReasons: ["First payee", "Account changed"],
          ticketType: "service_purchase_request",
          topFields: [
            { key: "applicant", value: "Morgan Lee" },
            { key: "amount", value: "EUR 2,400.00" },
            { key: "expectedPaymentDate", value: "2026-05-12" },
            { key: "supplier", value: "Acme Cloud" },
            { key: "paymentAccount", value: "Supplier IBAN FR76 **** 0189" },
          ],
        }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    expect(html).toContain("供应商");
    expect(html).toContain("Acme Cloud");
    expect(html).not.toContain("期望付款时间");
    expect(html).not.toContain("供应商收款账户");
    expect(html).toContain("确认提交这张审批单？");
    expect(html).toContain("First payee");
    expect(html).toContain("signed contract");
    expect(html).toContain("取消");
    expect(html).toContain("确认提交");
    expect(html).not.toContain("提交审批");
  });

  it("renders submitted state with an approval detail action without changing business state on navigation", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Submitted purpose.",
        entry: buildEntry({ approvalDetailHref: "/app/approvals/approval_ticket_1" }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => {
          throw new Error("navigation failed");
        },
        onRequestSubmit: () => undefined,
        submitState: {
          approvalDetailHref: "/app/approvals/approval_ticket_1",
          approvalTicketId: "approval_ticket_1",
          resultCurrentNode: "department_review",
          resultStatus: "pending_department_head",
          status: "submitted",
        },
      }),
    );

    expect(html).toContain("这张审批单已提交，当前不可重复提交。");
    expect(html).toContain("待部门负责人审批");
    expect(html).not.toContain("待财务审批");
    expect(html).not.toContain("pending_finance");
    expect(html).toContain("查看审批详情");
    expect(html).toContain("name=\"approval-amount\"");
    expect(html).toContain("aria-readonly=\"true\"");
    expect(html).toContain("disabled=\"\"");
    expect(html).toContain("cursor-not-allowed bg-[color:var(--surface)]");
    expect(html).toContain("min-h-11 rounded-[12px] px-5 text-[14px] font-bold");
    // AI 编辑注释：详情按钮在运行时会复用共享 Button 的默认字号；
    // 这里把 14px/20px 的内联样式作为回归断言，
    // 防止宿主样式覆盖后把“查看审批详情”重新放大成超出 PRD 的视觉尺寸。
    expect(html).toContain("font-size:14px");
    expect(html).toContain("line-height:20px");
    expect(html).toContain("border-radius:12px");
  });

  it("renders needs-review evidence as recognized and readonly after submit succeeds", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Submitted purpose.",
        entry: buildEntry({
          evidenceRows: [
            {
              allowedActions: [],
              extractedFields: ["supplier_name: IMB", "amount_ttc: 14 EUR"],
              fileName: "Invoice Redmond 08.21 OK.xls",
              id: "file_invoice_review_1",
              riskReasons: ["ocr_evidence_failed"],
              sourceName: "Invoice Redmond 08.21 OK.xls",
              status: "needs_review",
              statusLabel: "Review",
            },
          ],
        }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: {
          approvalDetailHref: "/app/approvals/approval_ticket_1",
          approvalTicketId: "approval_ticket_1",
          resultCurrentNode: "department_review",
          resultStatus: "pending_department_head",
          status: "submitted",
        },
      }),
    );

    expect(html).toContain("已识别");
    expect(html).not.toContain("Review OCR fields");
    expect(html).not.toContain(">Review</button>");
    expect(html).not.toContain("ocr_evidence_failed");
  });

  it("renders an already-submitted entry without a submit action on initial load", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Submitted purpose.",
        entry: buildEntry({
          approvalCurrentNode: "department_review",
          approvalDetailHref: "/app/approvals/approval_ticket_1",
          approvalStatus: "pending_department_head",
          cardStatus: "submitted",
          submitAction: null,
        }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    expect(html).toContain("待部门负责人审批");
    expect(html).not.toContain("待财务审批");
    expect(html).toContain("这张审批单已提交，当前不可重复提交。");
    expect(html).toContain("查看审批详情");
    expect(html).toContain("name=\"approval-amount\"");
    expect(html).toContain("disabled=\"\"");
    expect(html).toContain("aria-readonly=\"true\"");
    expect(html).not.toContain("提交审批");
  });

  it("renders duplicate reupload as a compact notice with optional original-card locator", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Submitted purpose.",
        entry: buildEntry({
          approvalDetailHref: "/app/approvals/approval_ticket_1",
          approvalStatus: "pending_finance",
          cardStatus: "submitted",
          duplicateExistingApproval: true,
          evidenceRows: [
            {
              allowedActions: [],
              extractedFields: [],
              fileName: "Rekins Dainis.pdf",
              id: "evidence-duplicate",
              riskReasons: [],
              sourceName: "Rekins Dainis.pdf",
              status: "recognized",
              statusLabel: "已识别",
            },
          ],
          originalCardAnchorMessageId: "assistant-original-approval",
          submitAction: null,
          ticketId: "approval_ticket_1",
        }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onLocateOriginalCard: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    expect(html).toContain("凭证已关联到已提交审批单");
    expect(html).toContain("这张凭证已包含在已有审批单中，系统不会重复创建报销申请。");
    expect(html).toContain("待财务审批");
    expect(html).toContain("EUR 128.40");
    expect(html).toContain("Alex Martin");
    expect(html).toContain("1");
    expect(html).toContain("Rekins Dainis.pdf");
    expect(html).toContain("查看审批详情");
    expect(html).toContain("定位到原审批卡");
    expect(html).not.toContain("报销事由 / 用途说明");
    expect(html).not.toContain("凭证处理结果");
  });

  it("hides duplicate reupload locator when the original card anchor is unavailable", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Submitted purpose.",
        entry: buildEntry({
          approvalDetailHref: "/app/approvals/approval_ticket_1",
          cardStatus: "submitted",
          duplicateExistingApproval: true,
          originalCardAnchorMessageId: undefined,
          submitAction: null,
        }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onLocateOriginalCard: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );

    expect(html).toContain("查看审批详情");
    expect(html).not.toContain("定位到原审批卡");
  });

  it("keeps submit action visible but disabled while canonical approval status is loading", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Submitted purpose.",
        entry: buildEntry(),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
        suppressSubmitAction: true,
      }),
    );

    expect(html).toContain("草稿已自动保存，待提交");
    expect(html).toContain("提交审批");
    expect(html).toContain("min-w-[160px]");
    expect(html).toContain("disabled=\"\"");
  });

  it("keeps controller submit action visible but disabled until canonical approval status resolves", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCardController, {
        copy: COPY,
        entry: buildEntry(),
        onOpenApprovalDetail: () => undefined,
        onResolveApprovalTicket: async () => ({
          action_logs: [],
          rule_hits: [],
          ticket: {
            amount_minor: 12840,
            company_id: "company_1",
            currency: "EUR",
            id: "approval_draft_expense_1",
            current_node: "department_review",
            source_channel: "desktop" as const,
            source_doc_id: "source_doc_1",
            status: "pending_department_head",
            ticket_type: "expense_claim",
            ticket_version: 4,
          },
        }),
        onSubmit: async () => ({
          approvalTicketId: "approval_draft_expense_1",
          resultCurrentNode: "department_review",
          resultStatus: "pending_department_head",
        }),
      }),
    );

    expect(html).toContain("草稿已自动保存，待提交");
    expect(html).toContain("提交审批");
    expect(html).toContain("disabled=\"\"");
  });

  it("hides submit action when backend reports the draft is no longer editable", () => {
    const html = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Submitted purpose.",
        entry: buildEntry(),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: {
          message: "approval draft is no longer editable",
          status: "failed",
          statusCode: 409,
        },
      }),
    );

    // AI 编辑注释：409 no longer editable 仍然属于草稿阶段上的失败提示，
    // 不应让右上角 badge 变成“提交失败”这一假状态；失败原因要留在正文提示。
    expect(html).toContain("草稿已自动保存，待提交");
    expect(html).toContain("后端未接受本次提交。");
    expect(html).toContain("approval draft is no longer editable");
    expect(html).not.toContain("提交审批");
    expect(html).not.toContain("min-w-[160px]");
  });

  it("shows unavailable, forbidden, stale, and failed states as backend-driven display states", () => {
    const unavailable = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Client visit train ticket.",
        entry: buildEntry({ submitAction: null }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );
    const forbidden = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Client visit train ticket.",
        entry: buildEntry({ cardStatus: "forbidden" }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { status: "idle" },
      }),
    );
    const stale = renderToStaticMarkup(
      createElement(MainChatApprovalSubmitCard, {
        confirmationOpen: false,
        copy: COPY,
        descriptionValue: "Client visit train ticket.",
        entry: buildEntry({ cardStatus: "stale" }),
        onCancelConfirmation: () => undefined,
        onDescriptionChange: () => undefined,
        onOpenApprovalDetail: () => undefined,
        onRequestSubmit: () => undefined,
        submitState: { message: "Version conflict", status: "failed" },
      }),
    );

    expect(unavailable).toContain("后端暂未返回可提交动作，请先完成必要核实。");
    expect(forbidden).toContain("当前账号无权提交这张草稿。");
    expect(stale).toContain("已有更新版本的草稿，请刷新后再提交。");
    expect(stale).toContain("Version conflict");
    // AI 编辑注释：`stale` / `submit_failed` 都是当前草稿上的提示或阻断原因，
    // 不是审批单本身进入了新的业务状态；右上角 badge 应继续表达“草稿已自动保存，待提交”，
    // 具体失败原因留在标题下方提示文案里，避免把版本冲突误渲染成状态枚举。
    expect(stale).toContain("草稿已自动保存，待提交");
    expect(stale).toContain("提交审批");
    expect(stale).toContain("disabled=\"\"");
    expect(stale).not.toContain("草稿已更新");
    expect(stale).not.toContain("提交失败");
  });

  it("keeps canonical approval detail polling wired for processing evidence rows", () => {
    const source = readProjectFile("src/components/copilot/main-chat-approval-submit-card.tsx");
    const viewModelSource = readProjectFile("src/lib/main-chat-approval-submit-card.ts");

    expect(source).toContain("MAIN_CHAT_APPROVAL_CANONICAL_REFRESH_INTERVAL_MS = 3000");
    expect(source).toContain("withMainChatApprovalCanonicalDetail");
    expect(source).toContain("shouldPollMainChatApprovalCanonicalDetail");
    expect(source).toContain("window.setTimeout");
    expect(source).toContain("window.clearTimeout");
    expect(viewModelSource).toContain("readWorkflowObjectList(workflowContext, \"ocr_evidence_items\")");
    expect(viewModelSource).toContain("buildCanonicalApprovalSubmitCardFromDetail");
  });

  it("keeps the approval card free of save-draft UI wiring", () => {
    const source = readProjectFile("src/components/copilot/main-chat-approval-submit-card.tsx");

    // AI 编辑注释：Main Chat 审批卡默认已经在后端生成待提交对象，
    // 页面只保留“提交审批”主动作。这里固定源码契约，避免后续把保存草稿按钮、
    // 保存成功提示或相关状态机重新接回用户可见卡片。
    expect(source).not.toContain("MAIN_CHAT_APPROVAL_SAVED_DRAFT_VISIBLE_MS");
    expect(source).not.toContain("savedDraftHintTimerRef");
    expect(source).not.toContain("onRequestSaveDraft");
    expect(source).not.toContain("saveState.status");
  });
});
