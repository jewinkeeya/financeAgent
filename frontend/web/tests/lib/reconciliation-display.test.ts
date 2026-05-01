import { describe, expect, it } from "vitest";

import {
  buildReconciliationWorkbenchMetrics,
  formatReconciliationAmount,
  formatReconciliationDate,
  getReconciliationActionKind,
  toReconciliationWorkbenchMetrics,
} from "../../src/lib/reconciliation-display";
import type { ReconciliationWorkbenchItem } from "../../src/lib/reconciliation-api";

const baseItem: ReconciliationWorkbenchItem = {
  allocation: null,
  approval: {
    amount_minor: 12050,
    counterparty_name: "Orange Business",
    currency: "EUR",
    due_date: null,
    expected_date: "2026-04-20T00:00:00Z",
    external_reference: "FAC-2026-001",
    id: "approval_ticket_1",
    reconciliation_status: "Partial_Match",
    status: "approved",
    ticket_type: "vendor_payment",
  },
  approval_ticket_id: "approval_ticket_1",
  batch_id: "batch_1",
  candidate_rank: 1,
  collision_group_key: null,
  created_at: "2026-04-20T00:00:00Z",
  match_confidence: "medium",
  match_id: "match_1",
  match_source: "scoring_engine",
  match_status: "multiple_candidates",
  notes: null,
  reconciliation_status: "Partial_Match",
  score: 72.5,
  transaction: {
    amount_minor: -12050,
    bank_reference: "BNP-001",
    booked_at: "2026-04-21T00:00:00Z",
    counterparty_name: "Orange Business",
    currency: "EUR",
    description: "Telecom payment",
    id: "txn_telecom_1",
    reconciliation_status: "Partial_Match",
  },
  transaction_id: "txn_telecom_1",
  updated_at: "2026-04-20T00:00:00Z",
};

describe("reconciliation display helpers", () => {
  it("summarizes approval-transaction match rows by manual handling state", () => {
    const metrics = buildReconciliationWorkbenchMetrics([
      baseItem,
      { ...baseItem, match_id: "match_2", reconciliation_status: "Matched" },
      { ...baseItem, match_id: "match_3", approval_ticket_id: null, approval: null, reconciliation_status: "Missing_Approval" },
    ]);

    // AI 编辑注释：工作台指标围绕 match row 的人工处理状态，而不是围绕
    // transactions 的收入/支出汇总，避免 Reconciliation 页面再次长得像流水台账。
    expect(metrics).toEqual({
      matched: 1,
      missingApproval: 1,
      needsAction: 2,
      partial: 1,
      total: 3,
    });
  });

  it("uses the backend workbench summary as global metric card counts", () => {
    const metrics = toReconciliationWorkbenchMetrics({
      matched: 20,
      missing_approval: 0,
      needs_action: 1,
      partial: 1,
      total: 21,
    });

    // AI 编辑注释：顶部统计卡展示整个工作台 summary，而不是当前 tab
    // 的当前页 rows；这样 All 与 Partial match 只改变列表，不改变统计卡总数。
    expect(metrics).toEqual({
      matched: 20,
      missingApproval: 0,
      needsAction: 1,
      partial: 1,
      total: 21,
    });
  });

  it("formats linked object facts without doing finance calculation in the browser", () => {
    expect(formatReconciliationAmount(-12050, "EUR", "en-US")).toBe("-€120.50");
    expect(formatReconciliationDate("2026-04-21T00:00:00Z", "en-US")).toBe("Apr 21, 2026");
    expect(getReconciliationActionKind(baseItem)).toBe("reviewAllocation");
    expect(getReconciliationActionKind({ ...baseItem, reconciliation_status: "Matched" })).toBe("open");
    expect(getReconciliationActionKind({ ...baseItem, transaction: null })).toBe("reviewMatch");
  });
});
