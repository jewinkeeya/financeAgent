import type {
  ClassificationRunResponseContract,
  ManualClassificationUpsertRequestContract,
  ManualClassificationUpsertResponseContract,
  ManualReconciliationAllocationResponseContract,
  ManualReconciliationTransactionAllocationDraftResponseContract,
  ManualReconciliationTransactionAllocationRequestContract,
  PcgCategoryListResponseContract,
  RunClassificationRequestContract,
  TransactionListItemContract,
  TransactionListResponseContract,
} from "@keeya/contracts";

import { requestJson } from "@/lib/api-client";

const CLASSIFICATION_API_PREFIX = "/api";

// 列表筛选条件直接对齐后端 `/api/transactions` 查询参数，
// 让列表页、分页和“重新运行分类”后的刷新共用同一份真实请求口径，
// 避免前端继续从 demo 数据或页面本地派生状态里拼接伪过滤结果。
export type TransactionListFilters = {
  classification_status?: string | null;
  page: number;
  page_size: number;
  period_from: string;
  period_to: string;
  reconciliation_status?: string | null;
};

export type TransactionDetailRecord = TransactionListItemContract & {
  reasoning?: string | null;
};

export type TransactionDetailInvoice = {
  amount_minor: number | null;
  currency: string | null;
  id: string;
  invoice_date: string | null;
  invoice_number: string | null;
  supplier_name: string | null;
};

export type TransactionDetailSnapshot = {
  approval_ticket_id: string | null;
  linked_invoice: TransactionDetailInvoice | null;
  transaction: TransactionDetailRecord;
};

function buildClassificationApiPath(path: string) {
  // 分类工作台相关接口都挂在 FastAPI classification router 的 `/api`
  // 前缀下；这里集中维护前缀，避免列表、详情、PCG 目录和人工修正各自手写根路径，
  // 再次出现浏览器请求命中 `/transactions`、`/pcg-categories` 根路径 404 的回归。
  return `${CLASSIFICATION_API_PREFIX}${path}`;
}

export function buildTransactionsListPath(filters: TransactionListFilters) {
  // 列表请求必须显式携带期间与分页，
  // 这样前端刷新、翻页、筛选都能回到同一个后端真相源，而不是在浏览器内二次裁剪。
  const params = new URLSearchParams({
    period_from: filters.period_from,
    period_to: filters.period_to,
  });
  if (filters.classification_status) {
    params.set("classification_status", filters.classification_status);
  }
  if (filters.reconciliation_status) {
    params.set("reconciliation_status", filters.reconciliation_status);
  }
  params.set("page", String(filters.page));
  params.set("page_size", String(filters.page_size));
  return buildClassificationApiPath(`/transactions?${params.toString()}`);
}

export function buildTransactionDetailPath(transactionId: string) {
  // 详情页只接受交易 id 作为主键入口，
  // 页面自身不拼审批单或票据路径，避免把关联关系判断下沉到前端。
  return buildClassificationApiPath(`/transactions/${encodeURIComponent(transactionId)}`);
}

export function buildTransactionAllocationDraftPath(transactionId: string) {
  // AI 编辑注释：流水详情页的手工对账先读取 transaction-scoped draft。
  // 候选审批单由后端按 approved / closed-approved 与 active allocation truth 过滤，
  // 前端不能再从通用 approvals 列表自行推断可选项。
  return buildClassificationApiPath(
    `/reconciliation/transactions/${encodeURIComponent(transactionId)}/allocation-draft`,
  );
}

export function buildTransactionAllocationsPath(transactionId: string) {
  // AI 编辑注释：保存入口固定在单笔流水 scoped route，
  // 后端会派生 allocation_group_id 并校验每一行的 bank_transaction_id 与 path 一致；
  // 这能防止详情页抽屉误写通用 allocation group 或触发自动匹配任务。
  return buildClassificationApiPath(
    `/reconciliation/transactions/${encodeURIComponent(transactionId)}/allocations`,
  );
}

export function buildRunClassificationPath(_payload: RunClassificationRequestContract) {
  // 批量分类入口与交易列表属于同一组 classification router，
  // 因此前端必须保持 `/api/classifications/run` 协议，不能绕过 `/api` 直连根路径。
  return buildClassificationApiPath("/classifications/run");
}

function buildTransactionClassifyPath(transactionId: string) {
  // 人工修正写接口也需要复用同一前缀，
  // 这样列表页和详情页提交时会命中真实写路径，而不是把 404 误判成鉴权或表单错误。
  return buildClassificationApiPath(`/transactions/${encodeURIComponent(transactionId)}/classify`);
}

export function buildPcgCategoriesPath(locale: string) {
  // PCG 分类目录和交易列表同属分类模块的读接口，
  // 这里显式保留 locale 查询参数，并统一走 `/api/pcg-categories`，确保多语言下拉
  // 命中后端真实路由，而不是浏览器同源静态资源根路径。
  const params = new URLSearchParams({ locale });
  return buildClassificationApiPath(`/pcg-categories?${params.toString()}`);
}

export async function fetchTransactions(filters: TransactionListFilters) {
  // 交易列表统一通过真实 API 读取，
  // 后续如果后端补充分页总数、过滤字段或租户校验，页面可以无缝继承。
  return requestJson<TransactionListResponseContract>(buildTransactionsListPath(filters));
}

export async function fetchTransactionDetail(transactionId: string) {
  return requestJson<TransactionDetailSnapshot>(buildTransactionDetailPath(transactionId));
}

export async function fetchTransactionAllocationDraft(transactionId: string) {
  return requestJson<ManualReconciliationTransactionAllocationDraftResponseContract>(
    buildTransactionAllocationDraftPath(transactionId),
  );
}

export async function fetchPcgCategories(locale: string) {
  return requestJson<PcgCategoryListResponseContract>(buildPcgCategoriesPath(locale));
}

export async function runClassificationForPeriod(payload: RunClassificationRequestContract) {
  // 页面只负责提交“期间批量分类”动作，
  // 真实的 reconciliation 前置、权限校验和异步编排全部留在后端应用层处理。
  return requestJson<ClassificationRunResponseContract>(buildRunClassificationPath(payload), {
    body: payload,
    method: "POST",
  });
}

export async function submitTransactionAllocations(
  transactionId: string,
  payload: ManualReconciliationTransactionAllocationRequestContract,
) {
  // AI 编辑注释：抽屉提交的是用户明确选择的审批单分录和金额，
  // 返回值来自正式人工 allocation 服务；前端只刷新详情，不把提交成功直接包装成自动匹配结论。
  return requestJson<ManualReconciliationAllocationResponseContract>(
    buildTransactionAllocationsPath(transactionId),
    {
      body: payload,
      method: "PUT",
    },
  );
}

export async function saveTransactionClassification(
  transactionId: string,
  payload: ManualClassificationUpsertRequestContract,
) {
  // 人工修正入口固定落到单笔交易接口，
  // 让列表页与详情页共用同一条写路径，避免两处页面各自维护不同的提交协议。
  return requestJson<ManualClassificationUpsertResponseContract>(
    buildTransactionClassifyPath(transactionId),
    {
      body: payload,
      method: "PUT",
    },
  );
}
