import type { LocaleCode } from "@/i18n/locales";
import type {
  PcgCategoryCreateRequest,
  PcgCategoryUpsertRequest,
  PcgSettingsItem,
} from "@/lib/pcg-settings-api";

export type PcgStatusFilter = "active" | "all" | "inactive";

export type PcgCategoryDraft = {
  accounting_standard: string;
  allow_manual_classification: boolean;
  balance_direction: "" | "CREDIT" | "DEBIT" | "MIXED";
  chart_version: string;
  color: string;
  display_name_en: string;
  display_name_fr: string;
  display_name_sme: string;
  display_name_zh: string;
  icon: string;
  industry_scope_input: string;
  is_active: boolean;
  label_en: string;
  label_fr: string;
  label_zh: string;
  legal_ref: string;
  needs_invoice: boolean;
  pcg_class: number;
  pcg_code: string;
  report_bucket: string;
};

export type PcgFilterArgs = {
  query: string;
  status: PcgStatusFilter;
};

export function createEmptyPcgCategoryDraft(): PcgCategoryDraft {
  // 这里放的是“新建表单默认值”，不是数据库默认值。
  // 这样即使后端默认值未来调整，前端也能明确控制首屏编辑体验。
  return {
    accounting_standard: "PCG_2026",
    allow_manual_classification: true,
    balance_direction: "",
    chart_version: "2026.01",
    color: "",
    display_name_en: "",
    display_name_fr: "",
    display_name_sme: "",
    display_name_zh: "",
    icon: "",
    industry_scope_input: "generic",
    is_active: true,
    label_en: "",
    label_fr: "",
    label_zh: "",
    legal_ref: "",
    needs_invoice: true,
    pcg_class: 6,
    pcg_code: "",
    report_bucket: "",
  };
}

export function createPcgCategoryDraft(item: PcgSettingsItem): PcgCategoryDraft {
  return {
    accounting_standard: item.accounting_standard,
    allow_manual_classification: item.allow_manual_classification,
    balance_direction: item.balance_direction ?? "",
    chart_version: item.chart_version,
    color: item.color ?? "",
    display_name_en: item.display_name_en ?? "",
    display_name_fr: item.display_name_fr,
    display_name_sme: item.display_name_sme,
    display_name_zh: item.display_name_zh ?? "",
    icon: item.icon ?? "",
    industry_scope_input: item.industry_scope.join(", "),
    is_active: item.is_active,
    label_en: item.label_en ?? "",
    label_fr: item.label_fr,
    label_zh: item.label_zh ?? "",
    legal_ref: item.legal_ref ?? "",
    needs_invoice: item.needs_invoice,
    pcg_class: item.pcg_class,
    pcg_code: item.pcg_code,
    report_bucket: item.report_bucket ?? "",
  };
}

export function buildCreatePayload(draft: PcgCategoryDraft): PcgCategoryCreateRequest {
  return {
    ...buildUpdatePayload(draft),
    pcg_code: draft.pcg_code.trim(),
  };
}

export function buildUpdatePayload(draft: PcgCategoryDraft): PcgCategoryUpsertRequest {
  // 表单态允许保留空串，真正发请求前统一折叠为 trim/null，
  // 避免后端收到大量只包含空白的“伪更新”值。
  return {
    accounting_standard: draft.accounting_standard.trim(),
    allow_manual_classification: draft.allow_manual_classification,
    balance_direction: draft.balance_direction || null,
    chart_version: draft.chart_version.trim(),
    color: toNullableString(draft.color),
    display_name_en: toNullableString(draft.display_name_en),
    display_name_fr: draft.display_name_fr.trim(),
    display_name_sme: draft.display_name_sme.trim(),
    display_name_zh: toNullableString(draft.display_name_zh),
    icon: toNullableString(draft.icon),
    industry_scope: parseIndustryScopeInput(draft.industry_scope_input),
    is_active: draft.is_active,
    label_en: toNullableString(draft.label_en),
    label_fr: draft.label_fr.trim(),
    label_zh: toNullableString(draft.label_zh),
    legal_ref: toNullableString(draft.legal_ref),
    needs_invoice: draft.needs_invoice,
    pcg_class: Number(draft.pcg_class),
    report_bucket: toNullableString(draft.report_bucket),
  };
}

export function filterPcgCategories(
  items: PcgSettingsItem[],
  { query, status }: PcgFilterArgs,
) {
  // 搜索词同时命中编码、展示名、标签、报表桶和行业范围，
  // 让运营维护主数据时不需要先记住字段归属再去切换筛选器。
  const normalizedQuery = query.trim().toLowerCase();

  return items.filter((item) => {
    if (status === "active" && !item.is_active) {
      return false;
    }
    if (status === "inactive" && item.is_active) {
      return false;
    }

    if (!normalizedQuery) {
      return true;
    }

    const haystacks = [
      item.pcg_code,
      item.label_fr,
      item.label_en ?? "",
      item.label_zh ?? "",
      item.display_name_sme,
      item.display_name_fr,
      item.display_name_en ?? "",
      item.display_name_zh ?? "",
      item.report_bucket ?? "",
      item.industry_scope.join(" "),
    ];

    return haystacks.some((value) => value.toLowerCase().includes(normalizedQuery));
  });
}

export function formatPcgTimestamp(value: string | null | undefined, locale: LocaleCode) {
  if (!value) {
    return null;
  }

  const timestamp = new Date(value);
  if (Number.isNaN(timestamp.getTime())) {
    return value;
  }

  // 这里只使用当前 UI locale 做展示格式化，不写死 en-US/fr-FR，
  // 这样页面语言切换后，更新时间列会自动跟随当前工作区语言。
  return new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(timestamp);
}

export function countPcgStatus(items: PcgSettingsItem[]) {
  const active = items.filter((item) => item.is_active).length;

  return {
    active,
    inactive: items.length - active,
    total: items.length,
  };
}

export function isPcgDraftSubmittable(draft: PcgCategoryDraft, mode: "create" | "edit") {
  if (mode === "create" && !draft.pcg_code.trim()) {
    return false;
  }

  return Boolean(
    draft.label_fr.trim() &&
      draft.display_name_sme.trim() &&
      draft.display_name_fr.trim() &&
      draft.accounting_standard.trim() &&
      draft.chart_version.trim(),
  );
}

function parseIndustryScopeInput(input: string) {
  // 维护页用逗号文本输入，提交前在这里统一做拆分、去重和兜底 generic，
  // 这样抽屉组件本身只负责收集输入，不承担数据归一化责任。
  const items = input
    .split(",")
    .map((value) => value.trim().toLowerCase())
    .filter(Boolean);

  return Array.from(new Set(items.length ? items : ["generic"]));
}

function toNullableString(value: string) {
  const normalized = value.trim();
  return normalized ? normalized : null;
}
