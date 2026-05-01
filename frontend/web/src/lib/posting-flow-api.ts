import { requestJson } from "@/lib/api-client";

export type PostingFlowStatus =
  | "draft"
  | "not_started"
  | "partially_posted"
  | "pending_posting"
  | "posted"
  | "reversed";

export type PostingFlowSummary = Record<PostingFlowStatus, number> & {
  total: number;
};

export type PostingFlowStageSummary = {
  count?: number | null;
  label?: string | null;
  latest_at?: string | null;
  status: string | null;
};

export type PostingFlowApprovalSummary = {
  approved_at: string | null;
  amount_minor: number | null;
  currency: string | null;
  external_reference: string | null;
  status: string;
  ticket_type: string | null;
};

export type PostingFlowListItem = {
  allocation_summary: PostingFlowStageSummary | null;
  approval: PostingFlowApprovalSummary;
  counterparty_name: string | null;
  journal_summary: PostingFlowStageSummary | null;
  open_item_summary: PostingFlowStageSummary | null;
  recognition_summary: PostingFlowStageSummary | null;
  report_readiness_summary: PostingFlowStageSummary | null;
  settlement_summary: PostingFlowStageSummary | null;
  status: PostingFlowStatus;
  ticket_id: string;
  updated_at: string | null;
};

export type PostingFlowListResponse = {
  company_id: string;
  items: PostingFlowListItem[];
  page: number;
  page_size: number;
  summary: PostingFlowSummary;
  total: number;
};

export type PostingFlowTimelineEvent = {
  description?: string | null;
  happened_at: string | null;
  label: string | null;
  status: string | null;
};

export type PostingFlowDetailResponse = PostingFlowListItem & {
  timeline?: {
    allocation?: PostingFlowTimelineEvent[] | null;
    approval?: PostingFlowTimelineEvent[] | null;
    journal?: PostingFlowTimelineEvent[] | null;
    open_item?: PostingFlowTimelineEvent[] | null;
    recognition?: PostingFlowTimelineEvent[] | null;
    report_readiness?: PostingFlowTimelineEvent[] | null;
    settlement?: PostingFlowTimelineEvent[] | null;
  } | null;
};

export type PostingFlowListFilters = {
  page: number;
  pageSize: number;
  status?: PostingFlowStatus | null;
};

const inFlightPostingFlowReads = new Map<string, Promise<unknown>>();

export function buildPostingFlowListPath(filters: PostingFlowListFilters) {
  // AI 编辑注释：Posting Flow 列表固定读取后端 `/api/posting/flow` read model。
  // 前端只传分页和后端允许的 canonical status，不从交易、分摊或分录接口拼装状态。
  const params = new URLSearchParams({
    page: String(filters.page),
    page_size: String(filters.pageSize),
  });
  if (filters.status) {
    params.set("status", filters.status);
  }
  return `/api/posting/flow?${params.toString()}`;
}

export function buildPostingFlowDetailPath(ticketId: string) {
  // AI 编辑注释：详情页只把审批单 id 作为 URL path 参数交给后端；
  // 对象是否存在、是否跨租户、是否已审批通过都由后端用同一条 detail route 隐身处理。
  return `/api/posting/flow/${encodeURIComponent(ticketId)}`;
}

export async function fetchPostingFlowList(filters: PostingFlowListFilters) {
  return dedupePostingFlowRead<PostingFlowListResponse>(buildPostingFlowListPath(filters));
}

export async function fetchPostingFlowDetail(ticketId: string) {
  return dedupePostingFlowRead<PostingFlowDetailResponse>(buildPostingFlowDetailPath(ticketId));
}

function dedupePostingFlowRead<T>(path: string) {
  const existingRequest = inFlightPostingFlowReads.get(path);
  if (existingRequest) {
    return existingRequest as Promise<T>;
  }

  // AI 编辑注释：Posting Flow 页在本地 React StrictMode 下会重放 mount effect。
  // 这里按完整 GET path 合并“正在飞行”的同一路径请求，只复用并发请求，不做结果缓存；
  // 请求结束后立即释放，保证用户切换筛选、重试或后端数据更新时仍会重新读取后端真相。
  const request = requestJson<T>(path).finally(() => {
    inFlightPostingFlowReads.delete(path);
  });
  inFlightPostingFlowReads.set(path, request);
  return request;
}
