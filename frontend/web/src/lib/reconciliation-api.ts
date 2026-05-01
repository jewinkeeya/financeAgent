import { requestJson } from "@/lib/api-client";

export type ReconciliationWorkbenchApproval = {
  amount_minor: number;
  counterparty_name: string | null;
  currency: string;
  due_date: string | null;
  expected_date: string | null;
  external_reference: string | null;
  id: string;
  reconciliation_status: string | null;
  status: string;
  ticket_type: string;
};

export type ReconciliationWorkbenchTransaction = {
  amount_minor: number;
  bank_reference: string | null;
  booked_at: string;
  counterparty_name: string | null;
  currency: string;
  description: string | null;
  id: string;
  reconciliation_status: string;
};

export type ReconciliationWorkbenchAllocation = {
  allocated_amount_minor: number;
  allocation_group_id: string | null;
  currency: string | null;
  line_count: number;
  status: string | null;
};

export type ReconciliationWorkbenchItem = {
  allocation: ReconciliationWorkbenchAllocation | null;
  approval: ReconciliationWorkbenchApproval | null;
  approval_ticket_id: string | null;
  batch_id: string | null;
  candidate_rank: number | null;
  collision_group_key: string | null;
  created_at: string;
  match_confidence: string | null;
  match_id: string;
  match_source: string | null;
  match_status: string;
  notes: string | null;
  reconciliation_status: string;
  score: number | null;
  transaction: ReconciliationWorkbenchTransaction | null;
  transaction_id: string | null;
  updated_at: string;
};

export type ReconciliationWorkbenchSummary = {
  matched: number;
  missing_approval: number;
  needs_action: number;
  partial: number;
  total: number;
};

export type ReconciliationWorkbenchResponse = {
  company_id: string;
  items: ReconciliationWorkbenchItem[];
  page: number;
  page_size: number;
  summary: ReconciliationWorkbenchSummary;
  total: number;
};

export type ReconciliationWorkbenchFilters = {
  page: number;
  pageSize: number;
  status?: string | null;
};

export function buildReconciliationWorkbenchPath(filters: ReconciliationWorkbenchFilters) {
  // AI 编辑注释：Reconciliation 页面读取的是审批单-流水匹配 read model。
  // 这里固定走 `/api/reconciliation/workbench`，避免侧栏入口再退回
  // `/api/transactions?reconciliation_status=...` 这种交易列表查询态。
  const params = new URLSearchParams({
    page: String(filters.page),
    page_size: String(filters.pageSize),
  });
  if (filters.status) {
    params.set("status", filters.status);
  }
  return `/api/reconciliation/workbench?${params.toString()}`;
}

export async function fetchReconciliationWorkbench(filters: ReconciliationWorkbenchFilters) {
  return requestJson<ReconciliationWorkbenchResponse>(buildReconciliationWorkbenchPath(filters));
}
