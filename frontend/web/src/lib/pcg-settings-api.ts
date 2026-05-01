import type { PcgBalanceDirection } from "@keeya/contracts";

import { requestJson } from "@/lib/api-client";

export type PcgSettingsItem = {
  accounting_standard: string;
  allow_manual_classification: boolean;
  balance_direction?: PcgBalanceDirection | null;
  chart_version: string;
  color?: string | null;
  created_at?: string | null;
  display_name_en?: string | null;
  display_name_fr: string;
  display_name_sme: string;
  display_name_zh?: string | null;
  icon?: string | null;
  industry_scope: string[];
  is_active: boolean;
  label_en?: string | null;
  label_fr: string;
  label_zh?: string | null;
  legal_ref?: string | null;
  needs_invoice: boolean;
  pcg_class: number;
  pcg_code: string;
  report_bucket?: string | null;
  updated_at?: string | null;
};

export type PcgSettingsCatalogResponse = {
  items: PcgSettingsItem[];
  total: number;
};

export type PcgCategoryUpsertRequest = {
  accounting_standard: string;
  allow_manual_classification: boolean;
  balance_direction?: PcgBalanceDirection | null;
  chart_version: string;
  color?: string | null;
  display_name_en?: string | null;
  display_name_fr: string;
  display_name_sme: string;
  display_name_zh?: string | null;
  icon?: string | null;
  industry_scope: string[];
  is_active: boolean;
  label_en?: string | null;
  label_fr: string;
  label_zh?: string | null;
  legal_ref?: string | null;
  needs_invoice: boolean;
  pcg_class: number;
  report_bucket?: string | null;
};

export type PcgCategoryCreateRequest = PcgCategoryUpsertRequest & {
  pcg_code: string;
};

export async function fetchPcgSettingsCatalog() {
  // 管理页只走 settings 命名空间接口，避免和生产分类查询接口耦合。
  return requestJson<PcgSettingsCatalogResponse>("/settings/pcg-categories");
}

export async function createPcgCategory(payload: PcgCategoryCreateRequest) {
  // 新增接口返回落库后的完整记录，页面据此刷新本地列表，
  // 不需要再补打一轮 list 请求。
  return requestJson<{ item: PcgSettingsItem }>("/settings/pcg-categories", {
    body: payload,
    method: "POST",
  });
}

export async function updatePcgCategory(
  pcgCode: string,
  payload: PcgCategoryUpsertRequest,
) {
  // 编码仍作为 URL 主键传递，防止编辑模式下误把主键字段也改掉。
  return requestJson<{ item: PcgSettingsItem }>(`/settings/pcg-categories/${encodeURIComponent(pcgCode)}`, {
    body: payload,
    method: "PATCH",
  });
}
