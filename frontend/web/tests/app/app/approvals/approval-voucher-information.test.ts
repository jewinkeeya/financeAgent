import type { ApprovalTicketDetailResponseContract } from "@keeya/contracts";
import { describe, expect, it } from "vitest";

import { buildVoucherInformationRows } from "@/app/app/approvals/[id]/approval-voucher-information";
import { createTranslator } from "@/i18n/translator";

const t = createTranslator("en-US", "approval");

function buildDetail(
  overrides: Partial<ApprovalTicketDetailResponseContract> = {},
): ApprovalTicketDetailResponseContract {
  return {
    action_logs: [],
    rule_hits: [],
    ticket: {
      amount_minor: 2260,
      applicant_id: "user_employee",
      company_id: "company_demo",
      currency: "EUR",
      current_node: "finance_review",
      evidence_source_file_ids: ["file_rekins_469660"],
      id: "approval_rekins_469660",
      source_channel: "desktop",
      source_doc_id: "file_rekins_469660",
      status: "pending_finance",
      ticket_type: "expense_claim",
      ticket_version: 1,
    },
    workflow_context: {},
    ...overrides,
  };
}

describe("approval voucher information rows", () => {
  it("renders duplicate claim risk as a label on the voucher instead of a system row", () => {
    // AI 编辑注释：截图里的 duplicate claim 是当前凭证的风险标签，
    // 不是第二条凭证数据；这个用例锁住单凭证审批详情的行数和标签归属。
    const rows = buildVoucherInformationRows({
      approvalId: "approval_rekins_469660",
      detail: buildDetail({
        rule_hits: [
          {
            company_id: "company_demo",
            hit_result: "hit",
            id: "rule_hit_duplicate_claim",
            reason: "risk tag matched",
            rule_code: "risk_tag:duplicate_claim",
            snapshot_json: { risk_tag: "duplicate_claim" },
            ticket_id: "approval_rekins_469660",
          },
        ],
      }),
      items: [
        {
          amount_minor: 2260,
          currency: "EUR",
          document_type: "Voucher",
          evidence_status: "reviewed",
          invoice_date: "2019-08-14",
          invoice_number: "J469660",
          source_file_id: "file_rekins_469660",
          source_name: "Rekins_469660 Portugal.pdf",
          supplier_name: "Izrakstīšanas datums: 14.08.2019",
          supplier_siren: "50203066901",
          supplier_tva_no: "LV50203066901",
        },
      ],
      locale: "en-US",
      t,
    });

    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({
      iconLabel: "PDF",
      sourceTitle: "Rekins_469660 Portugal.pdf",
      tagLabels: ["duplicate claim"],
    });
    expect(rows.some((row) => row.iconLabel === "SYS")).toBe(false);
  });

  it("shows only one Tax ID when supplier VAT and legal id are the same number", () => {
    // AI 编辑注释：欧洲票据里 VAT ID 常带国家前缀，而 legal id 可能是不带前缀的同一号码。
    // 摘要区只需要一个 Tax ID，避免审批人误以为两条不同的供应商身份信息。
    const rows = buildVoucherInformationRows({
      approvalId: "approval_rekins_469660",
      detail: buildDetail(),
      items: [
        {
          amount_minor: 2260,
          currency: "EUR",
          document_type: "Voucher",
          evidence_status: "reviewed",
          source_file_id: "file_rekins_469660",
          source_name: "Rekins_469660 Portugal.pdf",
          supplier_name: "Izrakstīšanas datums: 14.08.2019",
          supplier_siren: "50203066901",
          supplier_tva_no: "LV50203066901",
        },
      ],
      locale: "en-US",
      t,
    });

    expect(rows[0]?.sourceMeta).toBe("Tax ID LV50203066901");
  });

  it("keeps non-risk system checks as separate voucher context rows", () => {
    const rows = buildVoucherInformationRows({
      approvalId: "approval_rekins_469660",
      detail: buildDetail({
        rule_hits: [
          {
            company_id: "company_demo",
            hit_result: "hit",
            id: "rule_hit_owner_escalation",
            reason: "amount exceeds threshold",
            rule_code: "owner_escalation",
            snapshot_json: { threshold_minor: 100000 },
            ticket_id: "approval_rekins_469660",
          },
        ],
      }),
      items: [
        {
          amount_minor: 2260,
          currency: "EUR",
          document_type: "Voucher",
          evidence_status: "confirmed",
          source_file_id: "file_rekins_469660",
          source_name: "Rekins_469660 Portugal.pdf",
          supplier_name: "Izrakstīšanas datums: 14.08.2019",
        },
      ],
      locale: "en-US",
      t,
    });

    expect(rows).toHaveLength(2);
    expect(rows[1]).toMatchObject({
      iconLabel: "SYS",
      sourceTitle: "owner escalation",
      tagLabels: [],
    });
  });

  it("hides collection receivable precheck from voucher rows", () => {
    // AI 编辑注释：回款应收预检是审批决策上下文，不是用户上传或确认的凭证材料。
    // 审批详情的 Voucher information 区只展示 evidence 文件；否则 SYS 行会让用户误以为
    // “回款预检”也是一张凭证，并与真正的银行回单 / 发票材料混在一起。
    const rows = buildVoucherInformationRows({
      approvalId: "approval_collection_1",
      detail: buildDetail({
        rule_hits: [
          {
            company_id: "company_demo",
            hit_result: "hit",
            id: "rule_hit_collection_receivable_precheck",
            reason: "Collection receivable precheck found risks: collection_bank_reference_missing",
            rule_code: "collection_receivable_precheck",
            snapshot_json: {
              risk_codes: ["collection_bank_reference_missing"],
            },
            ticket_id: "approval_collection_1",
          },
        ],
        ticket: {
          ...buildDetail().ticket,
          id: "approval_collection_1",
          ticket_type: "customer_collection",
        },
      }),
      items: [
        {
          currency: "EUR",
          customer_name: "Acme Retail",
          document_type: "invoice",
          evidence_status: "confirmed",
          invoice_number: "INV-2026-07",
          received_amount_minor: 280000,
          source_file_id: "source_file_internal_1",
          source_name: "acme-invoice.pdf",
        },
      ],
      locale: "en-US",
      t,
    });

    expect(rows).toHaveLength(1);
    expect(rows.some((row) => row.iconLabel === "SYS")).toBe(false);
    expect(rows.map((row) => row.sourceTitle).join(" ")).not.toContain("collection receivable precheck");
  });

  it("uses duplicate claim source file ids to tag only the affected voucher", () => {
    const rows = buildVoucherInformationRows({
      approvalId: "approval_rekins_469660",
      detail: buildDetail({
        rule_hits: [
          {
            company_id: "company_demo",
            hit_result: "hit",
            id: "rule_hit_duplicate_claim",
            reason: "risk tag matched",
            rule_code: "risk_tag:duplicate_claim",
            snapshot_json: { risk_tag: "duplicate_claim" },
            ticket_id: "approval_rekins_469660",
          },
        ],
        workflow_context: {
          duplicate_claim_source_file_ids: ["file_rekins_469660"],
        },
      }),
      items: [
        {
          amount_minor: 2260,
          currency: "EUR",
          document_type: "Voucher",
          evidence_status: "reviewed",
          source_file_id: "file_rekins_469660",
          source_name: "Rekins_469660 Portugal.pdf",
          supplier_name: "Izrakstīšanas datums: 14.08.2019",
        },
        {
          amount_minor: 1299,
          currency: "EUR",
          document_type: "Voucher",
          evidence_status: "confirmed",
          source_file_id: "file_other_receipt",
          source_name: "Other receipt.pdf",
          supplier_name: "Other supplier",
        },
      ],
      locale: "en-US",
      t,
    });

    expect(rows).toHaveLength(2);
    expect(rows[0]?.tagLabels).toEqual(["duplicate claim"]);
    expect(rows[1]?.tagLabels).toEqual([]);
  });

  it("renders customer collection evidence with customer, contract, bank and material context", () => {
    // AI 编辑注释：回款审批的 evidence 摘要服务审批人快速判断客户回款材料，
    // 主展示必须优先使用客户、金额、合同/发票/银行引用等业务字段，
    // 不能把 source_file_id 这种技术追踪 ID 当成用户第一眼看到的凭证摘要。
    const rows = buildVoucherInformationRows({
      approvalId: "approval_collection_1",
      detail: buildDetail({
        ticket: {
          ...buildDetail().ticket,
          id: "approval_collection_1",
          ticket_type: "customer_collection",
        },
      }),
      items: [
        {
          bank_reference: "BANK-8821",
          contract_number: "CTR-2026-04",
          currency: "EUR",
          customer_name: "Acme Retail",
          document_type: "bank_receipt",
          evidence_status: "confirmed",
          invoice_number: "INV-2026-07",
          material_type: "Bank receipt",
          payment_date: "2026-04-22",
          received_amount_minor: 280000,
          source_file_id: "source_file_internal_1",
          source_name: "acme-bank-receipt.pdf",
        },
      ],
      locale: "en-US",
      t,
    });

    expect(rows[0]).toMatchObject({
      primaryLine: "Customer Acme Retail · Received amount €2,800.00",
      secondaryLine: "Date 2026-04-22 · Invoice no. INV-2026-07 · Contract CTR-2026-04",
      sourceMeta: "Bank reference BANK-8821 · Type Bank receipt",
      sourceTitle: "Bank receipt acme-bank-receipt.pdf",
    });
    expect(rows[0]?.primaryLine).not.toContain("source_file_internal_1");
    expect(rows[0]?.secondaryLine).not.toContain("source_file_internal_1");
  });

  it("shows review-recommended collection evidence as checked instead of needs review", () => {
    const rows = buildVoucherInformationRows({
      approvalId: "approval_collection_intergaz_08",
      detail: buildDetail({
        ticket: {
          ...buildDetail().ticket,
          id: "approval_collection_intergaz_08",
          ticket_type: "customer_collection",
        },
      }),
      items: [
        {
          amount_minor: 10765,
          currency: "EUR",
          evidence_status: "review_recommended",
          invoice_date: "2021-08-26",
          source_file_id: "file_collection_intergaz_08",
          source_name: "InterGaz 08.pdf",
          supplier_name: "Intergaz SIA",
        },
      ],
      locale: "en-US",
      t,
    });

    expect(rows[0]).toMatchObject({
      statusLabel: "Checked",
      tone: "warning",
    });
  });
});
