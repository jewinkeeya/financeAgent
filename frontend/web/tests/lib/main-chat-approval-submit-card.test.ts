import { describe, expect, it } from "vitest";

import {
  buildMainChatApprovalSubmitEntry,
  shouldRequireMainChatApprovalConfirmation,
  shouldPollMainChatApprovalCanonicalDetail,
  withMainChatApprovalCanonicalDetail,
  withMainChatApprovalCanonicalTicket,
  withMainChatApprovalOriginalCardAnchors,
  withMainChatApprovalSubmitDraft,
  withMainChatApprovalSubmitDescriptionDraft,
} from "../../src/lib/main-chat-approval-submit-card";

describe("main chat approval submit card view model", () => {
  it("builds an expense approval card without promoting merchant to top-level fields", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        action_token: "raw-token-must-not-leak",
        approval_submit_card: {
          amount: { currency: "EUR", display: "EUR 128.40", minor: 12840 },
          applicant: { id: "user_alex", name: "Alex Martin" },
          description: "Client visit train ticket.",
          evidence_rows: [
            {
              extracted_fields: ["Merchant: SNCF", "Amount: EUR 128.40", "Date: 2026-03-18", "Type: Travel"],
              id: "evidence_receipt_1",
              risk_reasons: ["Duplicate check clear"],
              source_name: "receipt.jpg",
              status: "confirmed",
              status_label: "Confirmed",
            },
          ],
          occurred_at: "2026-03-18",
          payment_account: { label: "FR76 3000 6000 0112 3456 7890 189", status: "identified" },
          status: "draft",
          submit_action: {
            method: "POST",
            path: "/api/approvals/drafts/approval_draft_expense_1/submit",
            payload: { ticket_id: "approval_draft_expense_1", ticket_version: 3 },
          },
          ticket_id: "approval_draft_expense_1",
          ticket_type: "expense_claim",
          ticket_version: 3,
          title: "March expense claim",
        },
        reply_kind: "approval_submit_card",
      },
      { anchorMessageId: "assistant-expense" },
    );

    expect(entry).toMatchObject({
      anchorMessageId: "assistant-expense",
      canonicalHydrationStatus: "snapshot",
      cardStatus: "draft",
      ticketId: "approval_draft_expense_1",
      ticketType: "expense_claim",
      ticketVersion: 3,
    });
    expect(entry?.topFields.map((field) => field.key)).toEqual(["applicant", "amount"]);
    expect(entry?.amountInputValue).toBe("128.40");
    expect(entry?.amountMinor).toBe(12840);
    expect(entry?.currency).toBe("EUR");
    expect(entry).not.toHaveProperty("saveDraftAction");
    expect(JSON.stringify(entry?.topFields)).not.toContain("SNCF");
    expect(JSON.stringify(entry?.evidenceRows)).toContain("Merchant: SNCF");
    expect(JSON.stringify(entry)).not.toContain("raw-token-must-not-leak");
    expect(shouldRequireMainChatApprovalConfirmation(entry)).toBe(false);
  });

  it("copies edited purpose text into the backend-provided submit action payload", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount: { currency: "EUR", display: "EUR 128.40", minor: 12840 },
          applicant_name: "Alex Martin",
          description: "Original train ticket purpose.",
          occurred_at: "2026-03-18",
          payment_account: { label: "FR76 3000 6000 0112 3456 7890 189", status: "identified" },
          status: "draft",
          submit_action: {
            method: "POST",
            path: "/api/approvals/drafts/approval_draft_expense_1/submit",
            payload: { ticket_id: "approval_draft_expense_1", ticket_version: 3 },
          },
          ticket_id: "approval_draft_expense_1",
          ticket_type: "expense_claim",
          ticket_version: 3,
          title: "March expense claim",
        },
        reply_kind: "approval_submit_card",
      },
      { anchorMessageId: "assistant-expense" },
    );

    const editedEntry = withMainChatApprovalSubmitDescriptionDraft(
      entry,
      "Updated client visit train ticket purpose.",
    );

    expect(editedEntry?.description).toBe("Updated client visit train ticket purpose.");
    expect(editedEntry?.submitAction?.path).toBe("/api/approvals/drafts/approval_draft_expense_1/submit");
    expect(editedEntry?.submitAction?.payload).toMatchObject({
      purpose_description: "Updated client visit train ticket purpose.",
      ticket_id: "approval_draft_expense_1",
      ticket_version: 3,
    });
  });

  it("uses persisted source file original_filename as evidence file display name", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount: { currency: "EUR", display: "EUR 185.00", minor: 18500 },
          description: "我要报销",
          evidence_rows: [
            {
              amount_ttc: 185,
              currency: "EUR",
              invoice_date: "2018-10-16",
              original_filename: "invoce Maik Bollig-1.pdf",
              source_file_id: "source_file_invoice_1",
              status: "confirmed",
            },
          ],
          status: "draft",
          ticket_id: "approval_draft_expense_1",
          ticket_type: "expense",
          ticket_version: 1,
        },
        reply_kind: "approval_submit_card",
      },
      { anchorMessageId: "assistant-expense" },
    );

    expect(entry?.evidenceRows[0]).toMatchObject({
      fileName: "invoce Maik Bollig-1.pdf",
      fileType: "PDF",
      sourceName: "invoce Maik Bollig-1.pdf",
    });
    expect(entry?.evidenceRows[0]?.fileName).not.toBe("source_file_invoice_1");
  });

  it("copies edited amount into the backend-provided draft submit action payload", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount: { currency: "EUR", display: "EUR 128.40", minor: 12840 },
          description: "Original train ticket purpose.",
          status: "draft",
          submit_action: {
            method: "POST",
            path: "/api/approvals/drafts/approval_draft_expense_1/submit",
            payload: { ticket_id: "approval_draft_expense_1", ticket_version: 3 },
          },
          ticket_id: "approval_draft_expense_1",
          ticket_type: "expense_claim",
          ticket_version: 3,
        },
        reply_kind: "approval_submit_card",
      },
      { anchorMessageId: "assistant-expense" },
    );

    const editedEntry = withMainChatApprovalSubmitDraft(entry, {
      amountMinor: 14567,
      description: "Updated amount.",
    });

    expect(editedEntry?.submitAction?.payload).toMatchObject({
      amount_minor: 14567,
      purpose_description: "Updated amount.",
      ticket_id: "approval_draft_expense_1",
      ticket_version: 3,
    });
    expect(editedEntry).not.toHaveProperty("saveDraftAction");
  });

  it("builds a service purchase card with supplier context but no payment execution field", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount: { currency: "EUR", display: "EUR 2,400.00", minor: 240000 },
          applicant_name: "Morgan Lee",
          description: "Annual cloud security review.",
          expected_payment_at: "2026-05-12",
          evidence_rows: [
            {
              extracted_fields: ["Quote: EUR 2,400.00", "Contract: 12 months", "IBAN: FR76 **** 0189"],
              id: "contract-1",
              source_name: "contract.pdf",
              status: "needs_review",
            },
          ],
          missing_fields: ["signed contract"],
          payment_account: { label: "Supplier IBAN FR76 **** 0189", status: "account_changed" },
          payment_execution_status: "paid",
          risk_reasons: ["First payee", "Account changed"],
          status: "draft",
          supplier_name: "Acme Cloud",
          ticket_id: "approval_draft_purchase_1",
          ticket_type: "service_purchase_request",
          title: "Cloud security service purchase",
        },
        reply_kind: "approval_submit_card",
      },
      { anchorMessageId: "assistant-purchase" },
    );

    expect(entry?.ticketType).toBe("service_purchase_request");
    expect(entry?.topFields.map((field) => field.key)).toEqual(["applicant", "amount", "supplier"]);
    expect(JSON.stringify(entry?.topFields)).toContain("Acme Cloud");
    expect(JSON.stringify(entry?.topFields)).not.toContain("paid");
    expect(shouldRequireMainChatApprovalConfirmation(entry)).toBe(true);
  });

  it("builds a customer collection card with customer context and canonical draft submit action", () => {
    // AI 编辑注释：回款草稿来自正式 approval_submit_card payload。
    // 测试只断言 payload 白名单字段的展示映射，不允许前端从聊天文本推断客户或到账事实。
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount: { currency: "EUR", display: "EUR 1,200.00", minor: 120000 },
          applicant_name: "Taylor Sales",
          collection_bank_ref: "BNK-20260428-001",
          customer_name: "Acme Retail",
          evidence_rows: [
            {
              bank_reference: "BNK-20260428-001",
              contract_number: "CTR-2026-04",
              currency: "EUR",
              customer_name: "Acme Retail",
              material_type: "customer receipt",
              original_filename: "customer-remittance.pdf",
              payment_date: "2026-04-28",
              received_amount: 1200,
              status: "confirmed",
            },
          ],
          expected_payment_at: "2026-04-30",
          payment_account: { label: "Company IBAN FR76 **** 0189", status: "identified" },
          purpose_description: "April customer collection follow-up.",
          status: "draft",
          submit_action: {
            enabled: true,
            ticket_id: "approval_collection_draft_1",
            ticket_version: 5,
            type: "approval.submit_draft",
          },
          ticket_id: "approval_collection_draft_1",
          ticket_type: "customer_collection",
          ticket_version: 5,
          title: "Customer collection approval",
        },
        reply_kind: "approval_submit_card",
      },
      { anchorMessageId: "assistant-collection" },
    );

    expect(entry?.ticketType).toBe("customer_collection");
    expect(entry?.topFields.map((field) => field.key)).toEqual(["applicant", "amount", "customer"]);
    expect(JSON.stringify(entry?.topFields)).toContain("Acme Retail");
    expect(JSON.stringify(entry?.topFields)).not.toContain("Company IBAN");
    expect(JSON.stringify(entry?.topFields)).not.toContain("2026-04-30");
    expect(entry?.submitAction).toEqual({
      method: "POST",
      path: "/api/approvals/drafts/approval_collection_draft_1/submit",
      payload: { ticket_version: 5 },
    });
    expect(entry?.evidenceRows[0]).toMatchObject({
      amountDisplay: "1200 EUR",
      dateLabel: "2026-04-28",
      fileName: "customer-remittance.pdf",
      merchantName: "Acme Retail",
      typeLabel: "customer receipt",
    });
    expect(entry?.evidenceRows[0]?.extractedFields).toContain("customer_name: Acme Retail");
    expect(entry?.evidenceRows[0]?.extractedFields).toContain("bank_reference: BNK-20260428-001");
    expect(entry?.evidenceRows[0]?.extractedFields).toContain("payment_date: 2026-04-28");
    expect(entry?.evidenceRows[0]?.extractedFields).toContain("received_amount: 1200 EUR");
  });

  it("normalizes the standalone PRD collection_followup name to the canonical customer_collection type", () => {
    // AI 编辑注释：独立版原型里的 collection_followup 只能作为输入别名。
    // 前端 view model 必须统一输出 customer_collection，和后端审批对象保持同一个类型口径。
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount_minor: 83000,
          counterparty_name: "Legacy Customer",
          currency: "EUR",
          purpose_description: "Legacy prototype payload.",
          status: "draft",
          ticket_id: "approval_collection_legacy_1",
          ticket_type: "collection_followup",
          ticket_version: 1,
        },
        reply_kind: "approval_submit_card",
      },
      { anchorMessageId: "assistant-collection-legacy" },
    );

    expect(entry?.ticketType).toBe("customer_collection");
    expect(entry?.topFields.map((field) => field.key)).toEqual(["amount", "customer"]);
    expect(JSON.stringify(entry?.topFields)).toContain("Legacy Customer");
  });

  it("builds a card from approval preparation payload with blocked review evidence", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount_minor: 0,
          currency: "EUR",
          evidence_rows: [
            {
              allowed_actions: ["open_pending"],
              blocking_codes: ["ocr_evidence_pending_confirmation"],
              card_status: "needs_review",
              confirmation_status: "pending_review",
              evidence_status: "pending_confirmation",
              invoice_date: "2019-08-05",
              source_file_id: "file_invoice_pending_1",
              supplier_name: "ACME SAS",
              verification_status: "WARN",
            },
          ],
          missing_fields: ["ocr_evidence", "amount_minor"],
          ocr_evidence_consumer_readiness: "blocked",
          purpose_description: "我要报销这张发票",
          risk_reasons: ["ocr_evidence_pending_confirmation"],
          source_file_id: "file_invoice_pending_1",
          status: "draft",
          submit_action: {
            blocked_reasons: ["ocr_evidence_pending_confirmation"],
            enabled: false,
            ticket_id: "approval_draft_pending_1",
            ticket_version: 1,
            type: "approval.submit_draft",
          },
          ticket_id: "approval_draft_pending_1",
          ticket_type: "expense",
          ticket_version: 1,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-preparation" },
    );

    expect(entry).toMatchObject({
      cardStatus: "ocr_pending_confirmation",
      description: "我要报销这张发票",
      ticketId: "approval_draft_pending_1",
      ticketType: "expense_claim",
    });
    expect(entry?.submitAction).toBeNull();
    expect(entry).not.toHaveProperty("saveDraftAction");
    expect(entry?.missingFields).toEqual(["ocr_evidence", "amount_minor"]);
    expect(entry?.riskReasons).toEqual([]);
    expect(entry?.evidenceRows[0]).toMatchObject({
      allowedActions: ["open_pending"],
      id: "file_invoice_pending_1",
      riskReasons: ["ocr_evidence_pending_confirmation"],
      sourceName: "file_invoice_pending_1",
      status: "needs_review",
    });
    expect(entry?.evidenceRows[0]?.extractedFields).toContain("supplier_name: ACME SAS");
    expect(entry?.evidenceRows[0]?.extractedFields).toContain("invoice_date: 2019-08-05");
  });

  it("treats collection review-recommended legal warnings as recognized evidence", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount_minor: 10765,
          currency: "EUR",
          evidence_rows: [
            {
              amount_ttc: 107.65,
              currency: "EUR",
              evidence_status: "review_recommended",
              invoice_date: "2021-08-26",
              source_file_id: "file_collection_intergaz_08",
              source_name: "InterGaz 08.pdf",
              supplier_name: "Intergaz SIA",
              warning_codes: ["LEGAL_ELEMENT_RISK"],
            },
          ],
          ocr_evidence_consumer_readiness: "ready",
          purpose_description: "提交收款确认审批",
          status: "draft",
          submit_action: {
            enabled: true,
            ticket_id: "approval_collection_intergaz_08",
            ticket_version: 1,
            type: "approval.submit_draft",
          },
          ticket_id: "approval_collection_intergaz_08",
          ticket_type: "customer_collection",
          ticket_version: 1,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-collection" },
    );

    expect(entry).toMatchObject({
      cardStatus: "draft",
      ticketType: "customer_collection",
    });
    expect(entry?.submitAction).toEqual({
      method: "POST",
      path: "/api/approvals/drafts/approval_collection_intergaz_08/submit",
      payload: { ticket_version: 1 },
    });
    expect(entry?.evidenceRows[0]).toMatchObject({
      riskReasons: ["LEGAL_ELEMENT_RISK"],
      status: "recognized",
    });
  });

  it("does not require submit confirmation for review-only OCR evidence reasons", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount_minor: 1500,
          currency: "EUR",
          evidence_rows: [
            {
              amount_ttc: 15,
              currency: "EUR",
              evidence_status: "failed",
              source_file_id: "file_invoice_failed_review_only_1",
              supplier_name: "MS",
              warning_codes: ["ocr_evidence_failed"],
            },
          ],
          purpose_description: "报销一下",
          risk_reasons: ["ocr_evidence_failed"],
          status: "draft",
          submit_action: {
            enabled: true,
            ticket_id: "approval_draft_failed_review_only_1",
            ticket_version: 4,
            type: "approval.submit_draft",
          },
          ticket_id: "approval_draft_failed_review_only_1",
          ticket_type: "expense",
          ticket_version: 4,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-failed-review-only" },
    );

    expect(entry).toMatchObject({
      cardStatus: "ocr_pending_confirmation",
      riskReasons: [],
    });
    expect(entry?.evidenceRows[0]).toMatchObject({
      riskReasons: ["ocr_evidence_failed"],
      status: "needs_review",
    });
    expect(entry?.submitAction).toEqual({
      method: "POST",
      path: "/api/approvals/drafts/approval_draft_failed_review_only_1/submit",
      payload: { ticket_version: 4 },
    });
    expect(shouldRequireMainChatApprovalConfirmation(entry)).toBe(false);
  });

  it("builds a draft submit action from backend typed submit_action when enabled", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount_minor: 82000,
          currency: "EUR",
          evidence_rows: [
            {
              amount_ttc: 820,
              card_status: "recognized",
              currency: "EUR",
              evidence_status: "confirmed",
              file_type: "pdf",
              mime_type: "application/pdf",
              invoice_date: "2019-08-05",
              source_name: "invoce Maik Bollig-1.pdf",
              source_file_id: "file_invoice_confirmed_1",
              supplier_name: "Maik Bollig Restaurant",
              voucher_type: "餐饮发票",
            },
          ],
          purpose_description: "申请支付供应商发票",
          status: "draft",
          submit_action: {
            enabled: true,
            ticket_id: "approval_draft_purchase_1",
            ticket_version: 4,
            type: "approval.submit_draft",
          },
          ticket_id: "approval_draft_purchase_1",
          ticket_type: "external_service_purchase",
          ticket_version: 4,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-enabled-submit" },
    );

    expect(entry?.ticketType).toBe("service_purchase_request");
    expect(entry?.cardStatus).toBe("draft");
    expect(entry?.submitAction).toEqual({
      method: "POST",
      path: "/api/approvals/drafts/approval_draft_purchase_1/submit",
      payload: { ticket_version: 4 },
    });
    expect(entry?.evidenceRows[0]?.status).toBe("recognized");
    expect(entry?.evidenceRows[0]?.extractedFields).toContain("amount_ttc: 820 EUR");
    expect(entry?.evidenceRows[0]).toMatchObject({
      amountDisplay: "820 EUR",
      dateLabel: "2019-08-05",
      fileName: "invoce Maik Bollig-1.pdf",
      fileType: "PDF",
      merchantName: "Maik Bollig Restaurant",
      typeLabel: "餐饮发票",
    });
  });

  it("keeps duplicate claim draft submittable while requiring confirmation", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount_minor: 2000000,
          currency: "EUR",
          evidence_rows: [
            {
              amount_ttc: 20000,
              card_status: "recognized",
              currency: "EUR",
              evidence_status: "confirmed",
              source_file_id: "file_invoice_duplicate_claim_1",
              supplier_name: "ACME SAS",
            },
          ],
          purpose_description: "帮我报销一下",
          risk_reasons: ["duplicate_claim"],
          status: "draft",
          submit_action: {
            enabled: true,
            ticket_id: "approval_draft_duplicate_claim_1",
            ticket_version: 2,
            type: "approval.submit_draft",
          },
          ticket_id: "approval_draft_duplicate_claim_1",
          ticket_type: "expense",
          ticket_version: 2,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-duplicate-claim" },
    );

    expect(entry).toMatchObject({
      cardStatus: "draft",
      riskReasons: ["duplicate_claim"],
      ticketId: "approval_draft_duplicate_claim_1",
    });
    expect(entry?.submitAction).toEqual({
      method: "POST",
      path: "/api/approvals/drafts/approval_draft_duplicate_claim_1/submit",
      payload: { ticket_version: 2 },
    });
    expect(shouldRequireMainChatApprovalConfirmation(entry)).toBe(true);
  });

  it("treats an already-submitted approval ticket as non-submittable on entry", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount_minor: 180000,
          currency: "EUR",
          current_node: "finance_review",
          evidence_rows: [
            {
              evidence_status: "reviewed",
              original_filename: "invoice A & MT Anlagen & Maschinen Technology.pdf",
              risk_reasons: ["ocr_evidence_failed"],
              source_file_id: "file_invoice_confirmed_1",
              status_label: "Review",
            },
          ],
          purpose_description: "我要报销",
          status: "pending_finance",
          submit_action: {
            enabled: true,
            ticket_id: "approval_draft_already_submitted_1",
            ticket_version: 2,
            type: "approval.submit_draft",
          },
          ticket_id: "approval_draft_already_submitted_1",
          ticket_type: "expense",
          ticket_version: 2,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-already-submitted" },
    );

    expect(entry).toMatchObject({
      approvalCurrentNode: "finance_review",
      approvalDetailHref: "/app/approvals/approval_draft_already_submitted_1",
      approvalStatus: "pending_finance",
      cardStatus: "submitted",
      submitAction: null,
      ticketId: "approval_draft_already_submitted_1",
      ticketType: "expense_claim",
    });
    expect(entry?.evidenceRows[0]).toMatchObject({
      riskReasons: [],
      status: "recognized",
      statusLabel: null,
    });
  });

  it("links a duplicate reupload notice to an earlier approval card anchor", () => {
    const originalEntry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount_minor: 70200,
          currency: "EUR",
          current_node: "finance_review",
          evidence_rows: [{ evidence_status: "confirmed", source_file_id: "file_invoice_1" }],
          status: "pending_finance",
          ticket_id: "approval_draft_duplicate_anchor_1",
          ticket_type: "expense",
          ticket_version: 2,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-original-approval" },
    );
    const duplicateEntry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount_minor: 70200,
          currency: "EUR",
          duplicate_existing_approval: true,
          evidence_rows: [
            {
              evidence_status: "confirmed",
              original_filename: "Rekins Dainis.pdf",
              source_file_id: "file_invoice_1",
            },
          ],
          status: "pending_finance",
          ticket_id: "approval_draft_duplicate_anchor_1",
          ticket_type: "expense",
          ticket_version: 2,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-duplicate-reupload" },
    );

    const linkedEntries = withMainChatApprovalOriginalCardAnchors([
      originalEntry!,
      duplicateEntry!,
    ]);

    expect(linkedEntries[1]).toMatchObject({
      duplicateExistingApproval: true,
      originalCardAnchorMessageId: "assistant-original-approval",
    });
  });

  it("keeps duplicate reupload locate action unavailable when no earlier card is loaded", () => {
    const duplicateEntry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount_minor: 70200,
          currency: "EUR",
          duplicate_existing_approval: true,
          evidence_rows: [
            {
              evidence_status: "confirmed",
              original_filename: "Rekins Dainis.pdf",
              source_file_id: "file_invoice_1",
            },
          ],
          status: "pending_finance",
          ticket_id: "approval_draft_duplicate_anchor_1",
          ticket_type: "expense",
          ticket_version: 2,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-duplicate-reupload" },
    );

    const linkedEntries = withMainChatApprovalOriginalCardAnchors([duplicateEntry!]);

    expect(linkedEntries[0]).toMatchObject({
      duplicateExistingApproval: true,
      originalCardAnchorMessageId: undefined,
    });
  });

  it("preserves duplicate reupload notice when canonical approval detail refreshes", () => {
    const duplicateEntry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount_minor: 70200,
          currency: "EUR",
          duplicate_existing_approval: true,
          evidence_rows: [
            {
              amount_ttc: 702,
              currency: "EUR",
              evidence_status: "confirmed",
              original_filename: "Rekins Dainis.pdf",
              source_file_id: "file_invoice_1",
            },
          ],
          status: "pending_finance",
          ticket_id: "approval_draft_duplicate_anchor_1",
          ticket_type: "expense",
          ticket_version: 2,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-duplicate-reupload" },
    );

    const refreshedEntry = withMainChatApprovalCanonicalDetail(duplicateEntry, {
      action_logs: [],
      rule_hits: [],
      ticket: {
        amount_minor: 70200,
        company_id: "company_1",
        currency: "EUR",
        id: "approval_draft_duplicate_anchor_1",
        source_channel: "desktop",
        source_doc_id: "file_invoice_1",
        status: "pending_finance",
        ticket_type: "expense",
        ticket_version: 2,
      },
      workflow_context: {
        ocr_evidence_consumer_readiness: "ready",
        ocr_evidence_items: [
          {
            amount_ttc: 702,
            blocking_codes: [],
            currency: "EUR",
            evidence_status: "confirmed",
            original_filename: "Rekins Dainis.pdf",
            source_file_id: "file_invoice_1",
            supplier_name: "Dainis",
            warning_codes: [],
          },
        ],
      },
    });

    expect(refreshedEntry).toMatchObject({
      anchorMessageId: "assistant-duplicate-reupload",
      cardStatus: "submitted",
      duplicateExistingApproval: true,
      ticketId: "approval_draft_duplicate_anchor_1",
    });
    expect(refreshedEntry?.submitAction).toBeNull();
  });

  it("refreshes a restored draft card from the canonical approval ticket status on entry", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount_minor: 180000,
          currency: "EUR",
          purpose_description: "我要报销",
          status: "draft",
          submit_action: {
            enabled: true,
            ticket_id: "approval_draft_restored_1",
            ticket_version: 1,
            type: "approval.submit_draft",
          },
          ticket_id: "approval_draft_restored_1",
          ticket_type: "expense",
          ticket_version: 1,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-restored-draft" },
    );

    const refreshedEntry = withMainChatApprovalCanonicalTicket(entry, {
      current_node: "department_review",
      id: "approval_draft_restored_1",
      status: "pending_department_head",
      ticket_version: 2,
    });

    expect(refreshedEntry).toMatchObject({
      approvalCurrentNode: "department_review",
      approvalDetailHref: "/app/approvals/approval_draft_restored_1",
      approvalStatus: "pending_department_head",
      cardStatus: "submitted",
      submitAction: null,
      ticketVersion: 2,
    });
  });

  it("rebuilds evidence rows and submit action from canonical approval detail while OCR finishes", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        preview: {
          approval_submit_card: {
            evidence_rows: [
              {
                blocking_codes: ["ocr_evidence_missing_ocr_result"],
                card_status: "processing",
                confirmation_status: null,
                evidence_status: "missing_ocr_result",
                invoice_date: null,
                source_file_id: "file_invoice_processing_1",
                supplier_name: null,
                verification_status: null,
              },
            ],
            missing_fields: ["ocr_evidence"],
            ocr_evidence_consumer_readiness: "blocked",
            purpose_description: "申请支付供应商发票",
            risk_reasons: ["ocr_evidence_missing_ocr_result"],
            source_file_id: "file_invoice_processing_1",
            status: "draft",
            submit_action: {
              blocked_reasons: ["ocr_evidence_missing_ocr_result"],
              enabled: false,
              ticket_id: "approval_draft_processing_1",
              ticket_version: 1,
              type: "approval.submit_draft",
            },
            ticket_id: "approval_draft_processing_1",
            ticket_type: "external_service_purchase",
            ticket_version: 1,
          },
        },
        reply_kind: "ocr_task",
      },
      { anchorMessageId: "assistant-restored" },
    );

    const refreshedEntry = withMainChatApprovalCanonicalDetail(entry, {
      ticket: {
        amount_minor: 82000,
        company_id: "company_1",
        counterparty_name: "Chyuan-Woei Enterprise Co., LTD.",
        currency: "EUR",
        id: "approval_draft_processing_1",
        source_channel: "desktop",
        source_doc_id: "file_invoice_processing_1",
        status: "draft",
        ticket_type: "service_purchase_request",
        ticket_version: 2,
      },
      action_logs: [],
      rule_hits: [],
      workflow_context: {
        draft_missing_fields: [],
        ocr_evidence_consumer_readiness: "ready",
        ocr_evidence_items: [
          {
            amount_ttc: 820,
            category_id: "telecom_internet",
            blocking_codes: [],
            currency: "EUR",
            evidence_status: "confirmed",
            file_type: "PDF",
            invoice_date: "2026-03-18",
            pcg_account: "626",
            original_filename: "invoce Chyuan-Woei Enterprise Co., LTD.pdf",
            source_file_id: "file_invoice_processing_1",
            source_name: "invoce Chyuan-Woei Enterprise Co., LTD.pdf",
            supplier_name: "Chyuan-Woei Enterprise Co., LTD.",
            voucher_type: "Invoice",
            warning_codes: [],
          },
        ],
        purpose_description: "申请支付供应商发票",
      },
    });

    expect(refreshedEntry).toMatchObject({
      anchorMessageId: "assistant-restored",
      cardStatus: "draft",
      description: "申请支付供应商发票",
      amountInputValue: "820.00",
      riskReasons: [],
      ticketId: "approval_draft_processing_1",
      ticketVersion: 2,
    });
    expect(refreshedEntry?.submitAction).toEqual({
      method: "POST",
      path: "/api/approvals/drafts/approval_draft_processing_1/submit",
      payload: { ticket_version: 2 },
    });
    expect(refreshedEntry?.evidenceRows[0]).toMatchObject({
      amountDisplay: "820 EUR",
      categoryId: "telecom_internet",
      dateLabel: "2026-03-18",
      fileName: "invoce Chyuan-Woei Enterprise Co., LTD.pdf",
      fileType: "PDF",
      merchantName: "Chyuan-Woei Enterprise Co., LTD.",
      pcgAccount: "626",
      status: "recognized",
      typeLabel: "Invoice",
    });
  });

  it("keeps polling while only part of a multi voucher approval card has finished OCR", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          evidence_rows: [
            {
              blocking_codes: ["ocr_evidence_missing_ocr_result"],
              card_status: "processing",
              evidence_status: "missing_ocr_result",
              source_file_id: "file_invoice_processing_many_1",
            },
            {
              blocking_codes: ["ocr_evidence_missing_ocr_result"],
              card_status: "processing",
              evidence_status: "missing_ocr_result",
              source_file_id: "file_invoice_processing_many_2",
            },
          ],
          missing_fields: ["ocr_evidence"],
          ocr_evidence_consumer_readiness: "blocked",
          purpose_description: "报销两张凭证",
          status: "draft",
          ticket_id: "approval_draft_processing_many_1",
          ticket_type: "expense_claim",
          ticket_version: 1,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-processing-many" },
    );

    const refreshedEntry = withMainChatApprovalCanonicalDetail(entry, {
      action_logs: [],
      rule_hits: [],
      ticket: {
        amount_minor: 12050,
        company_id: "company_1",
        currency: "EUR",
        id: "approval_draft_processing_many_1",
        source_channel: "desktop",
        source_doc_id: "file_invoice_processing_many_1",
        status: "draft",
        ticket_type: "expense",
        ticket_version: 2,
      },
      workflow_context: {
        draft_missing_fields: ["ocr_evidence"],
        ocr_evidence_blocking_codes: ["ocr_evidence_missing_ocr_result"],
        ocr_evidence_consumer_readiness: "blocked",
        ocr_evidence_items: [
          {
            amount_ttc: 120.5,
            blocking_codes: [],
            currency: "EUR",
            evidence_status: "confirmed",
            invoice_date: "2026-04-17",
            source_file_id: "file_invoice_processing_many_2",
            supplier_name: "ACME SAS",
            warning_codes: [],
          },
          {
            blocking_codes: ["ocr_evidence_missing_ocr_result"],
            evidence_status: "missing_ocr_result",
            source_file_id: "file_invoice_processing_many_1",
            warning_codes: [],
          },
        ],
        purpose_description: "报销两张凭证",
      },
    });

    const rowStatusById = new Map(
      (refreshedEntry?.evidenceRows ?? []).map((row) => [row.id, row.status]),
    );
    expect(rowStatusById.get("file_invoice_processing_many_2")).toBe("recognized");
    expect(rowStatusById.get("file_invoice_processing_many_1")).toBe("processing");
    expect(refreshedEntry?.submitAction).toBeNull();
    expect(shouldPollMainChatApprovalCanonicalDetail(refreshedEntry)).toBe(true);
  });

  it("keeps reviewed evidence fields after canonical approval detail refresh", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          evidence_rows: [
            {
              blocking_codes: [],
              evidence_status: "failed",
              source_file_id: "file_invoice_reviewed_1",
              warning_codes: ["ocr_evidence_failed"],
            },
          ],
          missing_fields: ["amount_minor"],
          purpose_description: "报销",
          status: "draft",
          submit_action: {
            enabled: false,
            ticket_id: "approval_draft_reviewed_1",
            ticket_version: 1,
            type: "approval.submit_draft",
          },
          ticket_id: "approval_draft_reviewed_1",
          ticket_type: "expense",
          ticket_version: 1,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-reviewed" },
    );

    const refreshedEntry = withMainChatApprovalCanonicalDetail(entry, {
      action_logs: [],
      rule_hits: [],
      ticket: {
        amount_minor: 1400,
        company_id: "company_1",
        currency: "EUR",
        id: "approval_draft_reviewed_1",
        source_channel: "desktop",
        source_doc_id: "file_invoice_reviewed_1",
        status: "draft",
        ticket_type: "expense",
        ticket_version: 2,
      },
      workflow_context: {
        draft_missing_fields: [],
        evidence_reviews: [
          {
            reviewed_fields: { amount_ttc: 14, currency: "EUR" },
            source_file_id: "file_invoice_reviewed_1",
          },
        ],
        ocr_evidence_consumer_readiness: "ready",
        ocr_evidence_items: [
          {
            amount_ttc: 14,
            blocking_codes: [],
            currency: "EUR",
            evidence_status: "reviewed",
            source_file_id: "file_invoice_reviewed_1",
            warning_codes: ["ocr_evidence_failed"],
          },
        ],
        purpose_description: "报销",
      },
    });

    expect(refreshedEntry).toMatchObject({
      amountInputValue: "14.00",
      cardStatus: "ocr_pending_confirmation",
      ticketVersion: 2,
    });
    expect(refreshedEntry?.submitAction).toEqual({
      method: "POST",
      path: "/api/approvals/drafts/approval_draft_reviewed_1/submit",
      payload: { ticket_version: 2 },
    });
    expect(refreshedEntry?.evidenceRows[0]).toMatchObject({
      amountTtc: 14,
      currency: "EUR",
      status: "needs_review",
    });
  });

  it("prefers hydrated approval detail over archived approval card snapshot", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_card_hydration: {
          live_detail: {
            ticket: {
              amount_minor: 180000,
              company_id: "company_1",
              currency: "EUR",
              id: "approval_draft_hydrated_1",
              source_channel: "desktop",
              status: "pending_finance",
              ticket_type: "expense",
              ticket_version: 2,
            },
            action_logs: [],
            rule_hits: [],
            workflow_context: {
              purpose_description: "canonical approval detail",
            },
          },
          status: "fresh",
        },
        approval_card_ref: {
          business_ref_id: "approval_draft_hydrated_1",
          business_ref_type: "approval_ticket",
        },
        approval_submit_card: {
          amount_minor: 180000,
          currency: "EUR",
          purpose_description: "archived approval snapshot",
          status: "draft",
          submit_action: {
            enabled: true,
            ticket_id: "approval_draft_hydrated_1",
            ticket_version: 1,
            type: "approval.submit_draft",
          },
          ticket_id: "approval_draft_hydrated_1",
          ticket_type: "expense",
          ticket_version: 1,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-hydrated-approval" },
    );

    expect(entry).toMatchObject({
      anchorMessageId: "assistant-hydrated-approval",
      canonicalHydrationStatus: "fresh",
      cardStatus: "submitted",
      description: "canonical approval detail",
      submitAction: null,
      ticketId: "approval_draft_hydrated_1",
      ticketVersion: 2,
    });
  });

  it("applies lightweight live ticket hydration without treating evidence detail as fresh", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_card_hydration: {
          live_ticket: {
            current_node: "finance_review",
            id: "approval_ticket_snapshot_1",
            status: "pending_finance",
            ticket_id: "approval_ticket_snapshot_1",
            ticket_version: 4,
          },
          status: "ticket_snapshot",
        },
        approval_submit_card: {
          amount_minor: 180000,
          currency: "EUR",
          purpose_description: "archived approval snapshot",
          status: "draft",
          submit_action: {
            enabled: true,
            ticket_id: "approval_ticket_snapshot_1",
            ticket_version: 1,
            type: "approval.submit_draft",
          },
          ticket_id: "approval_ticket_snapshot_1",
          ticket_type: "expense",
          ticket_version: 1,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-ticket-snapshot" },
    );

    expect(entry).toMatchObject({
      approvalCurrentNode: "finance_review",
      approvalStatus: "pending_finance",
      canonicalHydrationStatus: "snapshot",
      cardStatus: "submitted",
      submitAction: null,
      ticketId: "approval_ticket_snapshot_1",
      ticketVersion: 4,
    });
  });

  it("marks restored approval card stale when canonical hydration is unavailable", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_card_hydration: {
          reason_code: "approval_ticket_not_found",
          status: "unavailable",
        },
        approval_submit_card: {
          amount_minor: 180000,
          currency: "EUR",
          purpose_description: "archived approval snapshot",
          status: "draft",
          submit_action: {
            enabled: true,
            ticket_id: "approval_draft_missing_1",
            ticket_version: 1,
            type: "approval.submit_draft",
          },
          ticket_id: "approval_draft_missing_1",
          ticket_type: "expense",
          ticket_version: 1,
        },
        reply_kind: "approval_preparation_card",
      },
      { anchorMessageId: "assistant-hydration-unavailable" },
    );

    expect(entry).toMatchObject({
      canonicalHydrationStatus: "unavailable",
      cardStatus: "stale",
      submitAction: null,
      ticketId: "approval_draft_missing_1",
    });
  });

  it("polls canonical approval detail only while evidence is still processing", () => {
    expect(
      shouldPollMainChatApprovalCanonicalDetail(
        buildMainChatApprovalSubmitEntry(
          {
            preview: {
              approval_submit_card: {
                evidence_rows: [
                  {
                    card_status: "processing",
                    evidence_status: "missing_ocr_result",
                    source_file_id: "file_invoice_processing_1",
                  },
                ],
                status: "draft",
                ticket_id: "approval_draft_processing_1",
                ticket_type: "expense_claim",
                ticket_version: 1,
              },
            },
            reply_kind: "ocr_task",
          },
          { anchorMessageId: "assistant-restored" },
        ),
      ),
    ).toBe(true);

    expect(
      shouldPollMainChatApprovalCanonicalDetail(
        buildMainChatApprovalSubmitEntry(
          {
            approval_submit_card: {
              evidence_rows: [
                {
                  evidence_status: "confirmed",
                  source_file_id: "file_invoice_confirmed_1",
                  status: "confirmed",
                },
              ],
              status: "draft",
              ticket_id: "approval_draft_confirmed_1",
              ticket_type: "expense_claim",
              ticket_version: 1,
            },
            reply_kind: "approval_submit_card",
          },
          { anchorMessageId: "assistant-confirmed" },
        ),
      ),
    ).toBe(false);
  });

  it("normalizes legacy approval submit paths to the FastAPI /api route prefix", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          amount: { currency: "EUR", display: "EUR 128.40", minor: 12840 },
          description: "Legacy persisted assistant card.",
          status: "draft",
          submit_action: {
            method: "POST",
            path: "/approvals/drafts/approval_draft_legacy_1/submit",
            payload: { ticket_version: 2 },
          },
          ticket_id: "approval_draft_legacy_1",
          ticket_type: "expense_claim",
          ticket_version: 2,
        },
        reply_kind: "approval_submit_card",
      },
      { anchorMessageId: "assistant-legacy-submit" },
    );

    // 历史 assistant metadata 可能已经持久化旧 `/approvals/**` 路径；
    // 归一后必须命中后端真实 `/api/approvals/**` router，避免刷新后继续触发 Not Found。
    expect(entry?.submitAction).toEqual({
      method: "POST",
      path: "/api/approvals/drafts/approval_draft_legacy_1/submit",
      payload: { ticket_version: 2 },
    });
  });

  it("restores a processing approval card from assistant metadata preview after refresh", () => {
    const entry = buildMainChatApprovalSubmitEntry(
      {
        preview: {
          approval_submit_card: {
            evidence_rows: [
              {
                blocking_codes: ["ocr_evidence_missing_ocr_result"],
                card_status: "processing",
                confirmation_status: null,
                evidence_status: "missing_ocr_result",
                invoice_date: null,
                source_file_id: "file_invoice_processing_1",
                supplier_name: null,
                verification_status: null,
              },
            ],
            missing_fields: ["ocr_evidence"],
            ocr_evidence_consumer_readiness: "blocked",
            purpose_description: "申请支付供应商发票",
            risk_reasons: ["ocr_evidence_missing_ocr_result"],
            source_file_id: "file_invoice_processing_1",
            status: "draft",
            submit_action: {
              blocked_reasons: ["ocr_evidence_missing_ocr_result"],
              enabled: false,
              ticket_id: "approval_draft_processing_1",
              ticket_version: 1,
              type: "approval.submit_draft",
            },
            ticket_id: "approval_draft_processing_1",
            ticket_type: "external_service_purchase",
            ticket_version: 1,
          },
        },
        reply_kind: "ocr_task",
      },
      { anchorMessageId: "assistant-restored" },
    );

    expect(entry).toMatchObject({
      anchorMessageId: "assistant-restored",
      cardStatus: "ocr_pending",
      description: "申请支付供应商发票",
      submitAction: null,
      ticketId: "approval_draft_processing_1",
      ticketType: "service_purchase_request",
    });
    expect(entry?.topFields.map((field) => field.key)).not.toContain("amount");
    expect(entry?.topFields.map((field) => field.key)).not.toContain("supplier");
    expect(entry?.evidenceRows[0]).toMatchObject({
      id: "file_invoice_processing_1",
      riskReasons: [],
      status: "processing",
    });
    expect(entry?.riskReasons).toEqual([]);
    expect(entry?.evidenceRows[0]?.extractedFields).toEqual([]);
  });

  it("does not build a submit card for future revenue approval payloads", () => {
    expect(
      buildMainChatApprovalSubmitEntry(
        {
          approval_submit_card: {
            ticket_id: "revenue_draft_1",
            ticket_type: "revenue_recognition",
          },
          reply_kind: "approval_submit_card",
        },
        { anchorMessageId: "assistant-revenue" },
      ),
    ).toBeNull();
  });

  it("maps backend OCR, stale, and permission states without deriving approval status locally", () => {
    const failedEntry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          ticket_id: "approval_draft_failed_1",
          ticket_type: "expense_claim",
          verification_status: "FAIL",
        },
        reply_kind: "approval_submit_card",
      },
      { anchorMessageId: "assistant-failed" },
    );
    const staleEntry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          action_failure_code: "version_mismatch",
          ticket_id: "approval_draft_stale_1",
          ticket_type: "expense_claim",
        },
        reply_kind: "approval_submit_card",
      },
      { anchorMessageId: "assistant-stale" },
    );
    const forbiddenEntry = buildMainChatApprovalSubmitEntry(
      {
        approval_submit_card: {
          action_failure_code: "forbidden",
          ticket_id: "approval_draft_forbidden_1",
          ticket_type: "service_purchase_request",
        },
        reply_kind: "approval_submit_card",
      },
      { anchorMessageId: "assistant-forbidden" },
    );

    expect(failedEntry?.cardStatus).toBe("ocr_failed");
    expect(staleEntry?.cardStatus).toBe("stale");
    expect(forbiddenEntry?.cardStatus).toBe("forbidden");
  });
});
