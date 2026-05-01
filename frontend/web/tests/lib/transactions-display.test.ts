import { describe, expect, it } from "vitest";

import {
  buildTransactionDetailFacts,
  buildTransactionLinkedEvidenceCards,
  buildTransactionManualActionItems,
  buildTransactionReconciliationPresentation,
  getTransactionPrimaryStatusMeta,
  isTransactionManualReconciliationAvailable,
} from "@/lib/transactions-display";
import type { ProjectTranslator } from "@/i18n/translator";
import type { TransactionDetailSnapshot } from "@/lib/transactions-api";

describe("transactions display adapter", () => {
  it("routes low confidence reconciliation rows to review instead of treating them as complete", () => {
    // AI 编辑注释：交易列表的操作按钮只根据后端对账摘要决定入口；
    // 低/中置信度或多候选时应进入人工复核，不能因为主状态已经写了 matched 就直接隐藏风险。
    const presentation = buildTransactionReconciliationPresentation({
      allocation_confidence: null,
      allocation_status: null,
      candidate_count: 2,
      match_confidence: "medium",
      match_score: 67,
      match_source: "scoring_engine",
      match_status: "multiple_candidates",
      reconciliation_status: "matched",
    });

    expect(presentation.action).toBe("review");
    expect(presentation.confidenceValue).toBe("67%");
    expect(presentation.tone).toBe("warning");
  });

  it("keeps confirmed allocations as completed reconciliation rows", () => {
    const presentation = buildTransactionReconciliationPresentation({
      allocation_confidence: 0.91,
      allocation_status: "confirmed",
      candidate_count: 1,
      match_confidence: "high",
      match_score: null,
      match_source: "manual",
      match_status: "unique_match",
      reconciliation_status: "matched",
    });

    expect(presentation.action).toBe("open");
    expect(presentation.confidenceValue).toBe("91%");
    expect(presentation.tone).toBe("success");
  });

  it("allows manual reconciliation from detail only while the transaction is not confirmed", () => {
    // AI 编辑注释：流水详情页的手动对账入口只能根据 detail API 返回的对账状态做显示判断。
    // 未匹配、部分匹配、pending 都应允许财务主动触发按 transaction_id 的对账任务；
    // 已匹配或已进入会计事件准备态则不应继续重复展示手动入口。
    expect(isTransactionManualReconciliationAvailable({ reconciliation_status: "pending" })).toBe(true);
    expect(isTransactionManualReconciliationAvailable({ reconciliation_status: "Missing_Approval" })).toBe(true);
    expect(isTransactionManualReconciliationAvailable({ reconciliation_status: "Partial_Match" })).toBe(true);
    expect(isTransactionManualReconciliationAvailable({ reconciliation_status: "unmatched" })).toBe(true);
    expect(
      isTransactionManualReconciliationAvailable({
        allocation_status: "confirmed",
        reconciliation_status: "Partial_Match",
      }),
    ).toBe(true);
    expect(isTransactionManualReconciliationAvailable({ reconciliation_status: "matched" })).toBe(false);
    expect(isTransactionManualReconciliationAvailable({ reconciliation_status: "Matched" })).toBe(false);
    expect(isTransactionManualReconciliationAvailable({ reconciliation_status: "ready_for_accounting_event" })).toBe(false);
  });

  it("splits manual action indicators into classification, reconciliation, and allocation items", () => {
    // AI 编辑注释：详情页摘要必须把三类人工待办拆开展示，
    // 但判断只能基于后端返回的状态字段，不能在前端创造新的业务状态。
    const items = buildTransactionManualActionItems({
      allocation_group_id: "allocation-group:manual:txn_1",
      allocation_status: "draft",
      candidate_count: 2,
      classification_status: "pending",
      match_status: "multiple_candidates",
      pcg_code: null,
      reconciliation_status: "Partial_Match",
    });

    expect(items.map((item) => item.key)).toEqual([
      "classification",
      "reconciliation",
      "allocation",
    ]);
    expect(items.every((item) => item.tone === "warning")).toBe(true);
  });

  it("does not create manual action indicators for finalized rows", () => {
    const items = buildTransactionManualActionItems({
      allocation_group_id: "allocation-group:manual:txn_1",
      allocation_status: "confirmed",
      candidate_count: 1,
      classification_status: "user_corrected",
      match_status: "unique_match",
      pcg_code: "626",
      reconciliation_status: "matched",
    });

    expect(items).toEqual([]);
  });

  it("builds linked evidence cards from invoice and approval anchors", () => {
    const cards = buildTransactionLinkedEvidenceCards(createTransactionDetailSnapshot(), "en-US", t);

    // AI 编辑注释：关联证据区应像凭证列表一样展示可打开的业务对象卡片，
    // 不再把匹配来源、候选数、置信度等内部对账信号铺成字段清单。
    expect(cards.map((card) => card.key)).toEqual(["invoice", "approval"]);
    expect(cards[0]).toMatchObject({
      badgeLabel: "INV",
      href:
        "/app/artifacts/invoices/invoice_42?source=transactions&return_to=%2Fapp%2Fartifacts%2Ftransactions%2Ftxn_42",
      title: "INV-42",
    });
    expect(cards[0]?.primaryLine).toContain("Orange");
    expect(cards[0]?.primaryLine).toContain("€185.00");
    expect(cards[1]).toMatchObject({
      badgeLabel: "APP",
      href: "/app/approvals/approval_42",
      title: "approval_42",
    });
    expect(cards.map((card) => `${card.kindLabel} ${card.title} ${card.primaryLine} ${card.metaLine}`).join(" ")).not.toMatch(
      /candidate|confidence|source|timeline|audit|action log|action history|\bhistory\b/i,
    );
  });

  it("uses reconciliation status as the transaction detail header status before classification status", () => {
    // AI 编辑注释：详情页顶部状态胶囊只保留一个主状态。
    // 对账状态属于银行流水对象本身；分类结果不再作为流水详情的状态兜底。
    const primary = getTransactionPrimaryStatusMeta({
      classification_status: "user_corrected",
      reconciliation_status: "matched",
    });
    const fallback = getTransactionPrimaryStatusMeta({
      classification_status: "user_corrected",
      reconciliation_status: "",
    });

    expect(primary.statusLabel).toBe("matched");
    expect(primary.statusVariant).toBe("success");
    expect(fallback.statusLabel).toBe("—");
    expect(fallback.statusVariant).toBe("default");
  });

  it("keeps statement facts free of PCG classification fields", () => {
    const details = buildTransactionDetailFacts(createTransactionDetailSnapshot(), "en-US", t);

    // AI 编辑注释：流水事实区只能展示银行侧事实。
    // PCG、分类来源、票据要求和分类状态都属于凭证/审批处理结论，不能混入流水本体。
    expect(details.map((detail) => detail.key)).toEqual([
      "amount",
      "booked_at",
      "counterparty",
      "bank_reference",
      "transaction_id",
      "description",
    ]);
    expect(details.map((detail) => `${detail.label} ${detail.value}`).join(" ")).not.toMatch(
      /pcg|classification|manual correction|needs invoice/i,
    );
  });
});

const t: ProjectTranslator = (key, values) => {
  const messages: Record<string, string> = {
    noLinkedInvoice: "No confirmed invoice evidence is linked to this transaction.",
    reviewClassification: "Classification decision",
    reviewClassificationDetail: "{status} · Source {source} · {confidence} confidence",
    reviewImported: "Statement entry",
    reviewImportedDetail: "Booked on {date} for {amount}.",
    reviewInvoice: "Invoice evidence",
    reviewInvoiceLinked: "Matched with invoice {invoice}.",
    reviewInvoiceUnlinked: "No confirmed invoice evidence is linked to this transaction.",
    reviewQueue: "Approval anchor",
    reviewQueueDescription: "Current approval reference from the transaction detail record.",
    reviewQueueEmpty: "No approval anchor is attached to this transaction.",
    reviewQueueOpen: "Approval ticket {id} is attached to this transaction.",
    matchedInvoices: "Invoice evidence",
    reconciliation: "Reconciliation",
    reconciliationStatus: "Matching status",
    source: "Source",
    confidence: "{value} confidence",
    candidate: "candidate",
    columnStatus: "Status",
    evidenceApprovalBadge: "APP",
    evidenceInvoiceBadge: "INV",
  };
  const template = messages[key] ?? key;
  return Object.entries(values ?? {}).reduce(
    (message, [name, value]) => message.replace(`{${name}}`, String(value)),
    template,
  );
};

function createTransactionDetailSnapshot(): TransactionDetailSnapshot {
  return {
    approval_ticket_id: "approval_42",
    linked_invoice: {
      amount_minor: 18500,
      currency: "EUR",
      id: "invoice_42",
      invoice_date: "2026-04-22",
      invoice_number: "INV-42",
      supplier_name: "Orange",
    },
    transaction: {
      amount_minor: -18500,
      bank_reference: "0004/16102018",
      booked_at: "2026-04-23",
      classification_status: "user_corrected",
      confidence: 0.98,
      counterparty_name: "Orange",
      currency: "EUR",
      description: "Telecom invoice payment",
      id: "txn_42",
      allocation_confidence: 0.91,
      allocation_status: "confirmed",
      candidate_count: 1,
      match_confidence: "high",
      match_score: 98,
      match_source: "invoice_reference",
      match_status: "unique_match",
      pcg_code: "626",
      reconciliation_status: "matched",
      source: "manual_correction",
    },
  };
}
