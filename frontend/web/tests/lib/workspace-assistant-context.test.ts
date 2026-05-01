import { describe, expect, it } from "vitest";
import type {
  ApprovalTicketDetailResponseContract,
  ReportArtifactContract,
} from "@keeya/contracts";

import { createTranslator } from "../../src/i18n/translator";
import { getInvoiceDetailViewModel } from "../../src/lib/invoices-display";
import type { InvoiceDetailRecord } from "../../src/lib/invoices-api";
import type { TaskInboxItem } from "../../src/lib/tasks-api";
import type { TransactionDetailSnapshot } from "../../src/lib/transactions-api";
import {
  buildApprovalWorkspaceArtifactContext,
  buildInvoiceWorkspaceArtifactContext,
  buildReportWorkspaceArtifactContext,
  buildTaskWorkspaceArtifactContext,
  buildTransactionWorkspaceArtifactContext,
} from "../../src/lib/workspace-assistant-context";

describe("workspace assistant artifact context", () => {
  it("serializes the current invoice detail for the sidebar assistant without leaking file URLs", () => {
    const detail = {
      category_label: null,
      confirmed_fields: {
        amount_ht: 18.68,
        amount_ttc: 22.6,
        currency: "EUR",
        invoice_date: "2019-08-14",
        invoice_number: "J469660",
        supplier_name: "omniva",
        tva_amount: 3.92,
      },
      invoice: {
        confirmation_status: "confirmed",
        currency: "EUR",
        id: "invoice_omniva_1",
        invoice_amount_minor: 2260,
        invoice_date: "2019-08-14",
        invoice_number: "J469660",
        invoice_status: "confirmed",
        match_state: "unmatched",
        ocr_confidence: 0.91,
        source_file: {
          created_at: "2026-04-29T00:35:00Z",
          download_url: "/source-files/source_file_omniva/download",
          file_name: "Rekins_469660 Portugal.HEIC",
          id: "source_file_omniva",
          mime_type: "image/heic",
          preview_url: "/source-files/source_file_omniva/preview",
        },
        source_file_id: "source_file_omniva",
        suggested_pcg_code: null,
        supplier_name: "omniva",
        verification_status: "PASS",
      },
      line_items: [
        {
          amount_minor: 1868,
          description: "Португалия, Courier Europe (Размер : S)",
          quantity: 1,
          tva_rate: 21,
          unit_price_minor: 1868,
        },
      ],
      matched_transaction: null,
    } satisfies InvoiceDetailRecord;
    const detailView = getInvoiceDetailViewModel({
      detail,
      locale: "en-US",
      t: createTranslator("en-US", "artifacts.invoices"),
    });

    const context = buildInvoiceWorkspaceArtifactContext({ detail, detailView });

    expect(context).toMatchObject({
      artifact_id: "invoice_omniva_1",
      artifact_type: "invoice",
      display_name: "omniva",
      module_hint: "ocr",
      source_file_id: "source_file_omniva",
      status: {
        category_state: "missing",
        confirmation_status: "confirmed",
        invoice_status: "confirmed",
        match_state: "unmatched",
        verification_status: "PASS",
      },
      summary: {
        amount_including_tax: "€22.60",
        category: null,
        category_display: "—",
        invoice_date: "2019-08-14",
        invoice_number: "J469660",
        supplier_name: "omniva",
      },
    });
    expect(context.line_items).toEqual([
      {
        amount: "€18.68",
        description: "Португалия, Courier Europe (Размер : S)",
        quantity: "1",
        tax_rate: "21%",
      },
    ]);
    expect(JSON.stringify(context)).not.toContain("download");
    expect(JSON.stringify(context)).not.toContain("/source-files/");
  });

  it("serializes the other workspace detail pages for the sidebar assistant", () => {
    const transactionContext = buildTransactionWorkspaceArtifactContext({
      locale: "en-US",
      snapshot: buildTransactionDetailSnapshot(),
    });
    expect(transactionContext).toMatchObject({
      artifact_id: "txn_aws_1",
      artifact_type: "transaction",
      display_name: "AWS-2026-03",
      module_hint: "reconciliation",
      status: {
        classification_status: "pending",
        reconciliation_status: "unmatched",
      },
      summary: {
        amount: "-€120.00",
        counterparty_name: "Amazon Web Services",
        pcg_code: "6135",
      },
    });
    expect(transactionContext.linked_refs).toEqual([
      { ref_id: "approval_aws_1", ref_type: "approval_ticket" },
      { ref_id: "invoice_aws_1", ref_type: "invoice", label: "AWS-INV-1" },
    ]);

    const reportContext = buildReportWorkspaceArtifactContext({
      artifact: buildReportArtifact(),
    });
    expect(reportContext).toMatchObject({
      artifact_id: "report_pnl_1",
      artifact_type: "report",
      display_name: "pnl 2026-03",
      module_hint: "reporting",
      status: {
        export_count: 1,
        is_finalized: false,
        verification_status: "WARN",
        warning_count: 1,
      },
      summary: {
        period_from: "2026-03-01",
        period_to: "2026-03-31",
        report_type: "pnl",
        version_no: 2,
      },
    });

    const approvalContext = buildApprovalWorkspaceArtifactContext({
      detail: buildApprovalDetail(),
      locale: "en-US",
    });
    expect(approvalContext).toMatchObject({
      artifact_id: "approval_aws_1",
      artifact_type: "approval_ticket",
      display_name: "expense_claim approval_aws_1",
      module_hint: "approval",
      status: {
        current_node: "finance_review",
        status: "submitted",
      },
      summary: {
        amount: "€220.00",
        currency: "EUR",
        ticket_type: "expense_claim",
      },
    });
    expect(approvalContext.linked_refs).toEqual([
      { ref_id: "txn_aws_1", ref_type: "transaction" },
      { ref_id: "source_file_aws_1", ref_type: "source_file" },
    ]);

    const taskContext = buildTaskWorkspaceArtifactContext({
      item: buildTaskInboxItem(),
    });
    expect(taskContext).toMatchObject({
      artifact_id: "task_item_1",
      artifact_type: "task",
      display_name: "Review OCR fields",
      module_hint: "ocr",
      source_file_id: "source_file_ocr_1",
      status: {
        action_state: "actionable",
        job_state: "requires_user_action",
        verification_status: "WARN",
      },
      summary: {
        business_ref_id: "source_file_ocr_1",
        business_ref_type: "source_file",
        job_type: "invoice_ocr",
      },
    });

    const serializedContexts = JSON.stringify([
      transactionContext,
      reportContext,
      approvalContext,
      taskContext,
    ]);
    expect(serializedContexts).not.toContain("action-token-hidden");
    expect(serializedContexts).not.toContain("download_url");
    expect(serializedContexts).not.toContain("storage-key-hidden");
    expect(serializedContexts).not.toContain("/tasks/inbox/task_item_1");
  });
});

function buildTransactionDetailSnapshot(): TransactionDetailSnapshot {
  return {
    approval_ticket_id: "approval_aws_1",
    linked_invoice: {
      amount_minor: 12000,
      currency: "EUR",
      id: "invoice_aws_1",
      invoice_date: "2026-03-18",
      invoice_number: "AWS-INV-1",
      supplier_name: "Amazon Web Services",
    },
    transaction: {
      amount_minor: -12000,
      bank_reference: "AWS-2026-03",
      booked_at: "2026-03-18T00:00:00Z",
      classification_status: "pending",
      confidence: 0.72,
      counterparty_name: "Amazon Web Services",
      currency: "EUR",
      description: "AWS cloud services",
      id: "txn_aws_1",
      pcg_code: "6135",
      reconciliation_status: "unmatched",
      source: "manual_correction",
    } as TransactionDetailSnapshot["transaction"],
  };
}

function buildReportArtifact(): ReportArtifactContract {
  return {
    company_id: "company_demo",
    disclaimer: null,
    errors: [],
    exports: [
      {
        checksum: "checksum-hidden",
        download_url: "/reports/report_pnl_1/export",
        export_format: "pdf",
        export_id: "export_report_pnl_1",
        file_name: "pnl.pdf",
        generated_at: "2026-04-01T00:00:00Z",
        mime_type: "application/pdf",
        size_bytes: 2048,
        storage_key: "storage-key-hidden",
      },
    ],
    generated_at: "2026-04-01T00:00:00Z",
    id: "report_pnl_1",
    is_finalized: false,
    period_from: "2026-03-01",
    period_key: "2026-03",
    period_to: "2026-03-31",
    report_family: "finance",
    report_type: "pnl",
    requested_template: null,
    snapshot_json: {},
    source_mode: "current",
    source_version: "v1",
    strict_mode: true,
    template_used: "pnl",
    trace_refs: [{ label: "Transaction AWS", ref_id: "txn_aws_1", ref_type: "transaction" }],
    trace_version: 1,
    verification_status: "WARN",
    version_no: 2,
    warnings: [{ code: "missing_owner_review", message: "Needs owner review", severity: "warning" }],
  };
}

function buildApprovalDetail(): ApprovalTicketDetailResponseContract {
  return {
    action_logs: [],
    rule_hits: [
      {
        company_id: "company_demo",
        hit_result: "warn",
        id: "rule_hit_1",
        reason: "Amount requires finance review",
        rule_code: "amount_threshold",
        snapshot_json: {},
        ticket_id: "approval_aws_1",
      },
    ],
    ticket: {
      amount_minor: 22000,
      company_id: "company_demo",
      currency: "EUR",
      current_node: "finance_review",
      evidence_source_file_ids: ["source_file_aws_1"],
      id: "approval_aws_1",
      matched_transaction_id: "txn_aws_1",
      source_channel: "desktop",
      source_doc_id: "source_file_aws_1",
      status: "submitted",
      ticket_type: "expense_claim",
      ticket_version: 3,
    },
    workflow_context: null,
  };
}

function buildTaskInboxItem(): TaskInboxItem {
  return {
    action_expires_at: "2026-04-29T12:00:00Z",
    action_round: "confirm_fields:4",
    action_state: "actionable",
    action_token: "action-token-hidden",
    blocker_surface: "verifier",
    business_context: "OCR review",
    business_ref_id: "source_file_ocr_1",
    business_ref_type: "source_file",
    business_title: "Review OCR fields",
    deadline_at: null,
    deeplink_url: "/tasks/inbox/task_item_1",
    display_summary: "Confirm extracted OCR fields",
    is_latest_message: true,
    item_id: "task_item_1",
    item_ref_type: "notification",
    job_id: "job_ocr_1",
    job_state: "requires_user_action",
    job_type: "invoice_ocr",
    job_version: 4,
    latest_deeplink_url: "/tasks/inbox/task_item_1?latest=1",
    latest_job_id: "job_ocr_1",
    latest_message: "Confirm fields",
    latest_notification_id: "notification_1",
    message_status: "sent",
    message_version: 4,
    next_action: "confirm_fields",
    ocr_candidate: null,
    reason_code: "ocr_requires_confirmation",
    reason_message: "OCR fields require confirmation",
    recommended_action: "retry_after_fix",
    requested_message_version: 4,
    required_actor_ref: "user_finance_1",
    required_actor_role: "finance",
    source_file_id: "source_file_ocr_1",
    stale_reason: null,
    submitted_at: "2026-04-29T10:00:00Z",
    submitter_label: "Finance",
    verification_status: "WARN",
    work_item_id: "work_item_ocr_1",
    work_item_state: "open",
  };
}
