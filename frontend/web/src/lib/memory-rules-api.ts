import type { AuthSessionContext } from "@keeya/contracts";

import { requestJson } from "@/lib/api-client";

export type MemoryRuleStatus = "active" | "archived";

export type MemoryRuleListItem = {
  company_id: string;
  counterparty_normalized: string;
  description: string;
  industry_type: string;
  name: string;
  pcg_code: string;
  relative_path: string;
  slug: string;
  status: MemoryRuleStatus | string;
  tags: string[];
  updated_at: string;
};

export type MemoryRule = MemoryRuleListItem & {
  apply_to_future: boolean;
  body: string;
  confidence: number;
  created_at: string;
  hit_count: number;
  source: string;
  source_channel: string;
};

export type MemoryRuleMutationRequest = {
  apply_to_future: boolean;
  confidence: number;
  counterparty_name: string;
  industry_type: null | string;
  pcg_code: string;
  reasoning: null | string;
};

type MemoryRuleListResponse = {
  items: MemoryRuleListItem[];
};

type MemoryRuleDetailResponse = {
  rule: MemoryRule;
};

type MemoryRuleMutationResponse = {
  created: boolean;
  rule: MemoryRule;
  updated: boolean;
};

type MemoryRuleLifecycleResponse = {
  changed: boolean;
  rule: MemoryRule;
};

export async function fetchMemoryRules(status?: MemoryRuleStatus) {
  // 中文注释：规则管理页需要同时支持 active / archived 视角。
  // 这里把 query string 拼装封装在 helper 内，避免页面层散落 endpoint 细节。
  return requestJson<MemoryRuleListResponse>(buildRulesPath(status));
}

export async function fetchMemoryRuleDetail(slug: string) {
  // 中文注释：memory 管理面沿用后端既有的 `/api/memory/**` 命名空间，
  // 与 `/auth/*`、`/settings/*` 这类直挂根路径的接口不同。这里必须显式保留
  // `/api` 前缀，否则浏览器经 `/finance-api` 网关转发后会落到不存在的
  // `/memory/*` FastAPI 路径，最终在页面上表现为 404 Not Found。
  return requestJson<MemoryRuleDetailResponse>(`/api/memory/rules/${encodeURIComponent(slug)}`);
}

export async function createMemoryRule(payload: MemoryRuleMutationRequest) {
  return requestJson<MemoryRuleMutationResponse>("/api/memory/rules", {
    body: payload,
    method: "POST",
  });
}

export async function updateMemoryRule(
  slug: string,
  payload: MemoryRuleMutationRequest,
) {
  return requestJson<MemoryRuleMutationResponse>(`/api/memory/rules/${encodeURIComponent(slug)}`, {
    body: payload,
    method: "PUT",
  });
}

export async function archiveMemoryRule(slug: string) {
  return requestJson<MemoryRuleLifecycleResponse>(
    `/api/memory/rules/${encodeURIComponent(slug)}/archive`,
    {
      method: "POST",
    },
  );
}

export async function reactivateMemoryRule(slug: string) {
  return requestJson<MemoryRuleLifecycleResponse>(
    `/api/memory/rules/${encodeURIComponent(slug)}/reactivate`,
    {
      method: "POST",
    },
  );
}

export function canManageMemoryRules(authContext: AuthSessionContext | null) {
  // 中文注释：规则库权限已经收敛到正式 action `memory.rule_write`。
  // 前端不能再从旧 permission package 或硬编码角色名倒推“谁应该能看到页面”。
  return Boolean(authContext?.permissions.allowed_actions.includes("memory.rule_write"));
}

export function toMemoryRuleListItem(rule: MemoryRule): MemoryRuleListItem {
  return {
    company_id: rule.company_id,
    counterparty_normalized: rule.counterparty_normalized,
    description: rule.description,
    industry_type: rule.industry_type,
    name: rule.name,
    pcg_code: rule.pcg_code,
    relative_path: rule.relative_path,
    slug: rule.slug,
    status: rule.status,
    tags: [...rule.tags],
    updated_at: rule.updated_at,
  };
}

function buildRulesPath(status?: MemoryRuleStatus) {
  if (!status) {
    return "/api/memory/rules";
  }

  const params = new URLSearchParams();
  params.set("status", status);
  return `/api/memory/rules?${params.toString()}`;
}
