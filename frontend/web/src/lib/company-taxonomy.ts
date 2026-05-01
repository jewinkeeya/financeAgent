import { COMPANY_INDUSTRY_NODES, type CompanyIndustryNode } from "./company-taxonomy-data";
import { COMPANY_INDUSTRY_GENERATED_LABELS } from "./company-taxonomy-generated-labels";
import { type CompanyScaleCode, type CompanyScaleOption, type LocaleCode } from "./company-profile-types";
import { getMessagesForLocale } from "@/i18n/messages";

export type CompanyIndustryPathSegment = {
  code: string;
  label: string;
  parentCode: string | null;
};

export type CompanyIndustryTreeNode = CompanyIndustryPathSegment & {
  children: CompanyIndustryTreeNode[];
};

export type CompanyIndustrySelection = {
  leaf: CompanyIndustryTreeNode | null;
  normalizedCode: string;
  pathCodes: string[];
  pathLabels: string[];
  segments: CompanyIndustryPathSegment[];
};

const INDUSTRY_INDEX = new Map(COMPANY_INDUSTRY_NODES.map((node) => [node.code, node] as const));
const INDUSTRY_CHILDREN = buildChildrenMap(COMPANY_INDUSTRY_NODES);
const INDUSTRY_TREE_CACHE = new Map<LocaleCode, CompanyIndustryTreeNode[]>();
const COMPANY_SCALE_LABELS: Record<LocaleCode, Record<CompanyScaleCode, string>> = {
  "en-US": {
    "1_10": "1-10",
    "10_50": "10-50",
    "50_250": "50-250",
    "250_plus": "250+",
  },
  "fr-FR": {
    "1_10": "1-10",
    "10_50": "10-50",
    "50_250": "50-250",
    "250_plus": "250+",
  },
};

const COMPANY_SCALE_ORDER: readonly CompanyScaleCode[] = ["1_10", "10_50", "50_250", "250_plus"];

const LEGACY_MAIN_BUSINESS_ALIASES: Record<string, string> = {
  "Professional Services": "724",
  "Retail": "521",
  "Restaurant": "621",
  "Software/Internet": "651",
  professional_services: "724",
  retail: "521",
  restaurant: "621",
  software_services: "651",
  unknown: "651",
};

const LEGACY_COMPANY_SCALE_ALIASES: Record<string, CompanyScaleCode> = {
  "1-10 employees (Micro)": "1_10",
  "10-50": "10_50",
  "11-50 employees": "10_50",
  "1-10": "1_10",
  "50-250": "50_250",
  "51-200 employees": "50_250",
  "200+ employees": "250_plus",
  "250+": "250_plus",
};

export const COMPANY_INDUSTRY_TREE = buildIndustryTree("en-US");

export function getCompanyScaleOptions(locale: LocaleCode): CompanyScaleOption[] {
  return COMPANY_SCALE_ORDER.map((code) => ({
    code,
    label: getCompanyScaleLabel(code, locale),
  }));
}

export function getCompanyScaleLabel(code: CompanyScaleCode | string, locale: LocaleCode): string {
  if (!isCompanyScaleCode(code)) {
    return "";
  }

  return COMPANY_SCALE_LABELS[locale][code];
}

export function normalizeCompanyScaleCode(value: string): CompanyScaleCode | "" {
  const trimmed = value.trim();

  if (!trimmed) {
    return "";
  }

  if (isCompanyScaleCode(trimmed)) {
    return trimmed;
  }

  return LEGACY_COMPANY_SCALE_ALIASES[trimmed] ?? "";
}

export function normalizeMainBusinessCode(value: string): string {
  const trimmed = value.trim();

  if (!trimmed) {
    return "";
  }

  if (INDUSTRY_INDEX.has(trimmed)) {
    return trimmed;
  }

  return LEGACY_MAIN_BUSINESS_ALIASES[trimmed] ?? trimmed;
}

export function getIndustryTree(locale: LocaleCode): CompanyIndustryTreeNode[] {
  const cached = INDUSTRY_TREE_CACHE.get(locale);
  if (cached) {
    return cached;
  }

  const tree = buildIndustryTree(locale);
  INDUSTRY_TREE_CACHE.set(locale, tree);
  return tree;
}

export function getIndustryChildren(code: string | null | undefined, locale: LocaleCode): CompanyIndustryTreeNode[] {
  if (!code) {
    return getIndustryTree(locale);
  }

  const normalizedCode = normalizeMainBusinessCode(code);
  return (INDUSTRY_CHILDREN.get(normalizedCode) ?? []).map((node) => buildTreeNode(node, locale));
}

export function getIndustryNode(code: string): CompanyIndustryNode | null {
  return INDUSTRY_INDEX.get(normalizeMainBusinessCode(code)) ?? null;
}

export function resolveIndustrySelection(value: string, locale: LocaleCode): CompanyIndustrySelection {
  const normalizedCode = normalizeMainBusinessCode(value);
  const leaf = INDUSTRY_INDEX.get(normalizedCode) ?? null;

  if (!leaf) {
    return {
      leaf: null,
      normalizedCode,
      pathCodes: [],
      pathLabels: [],
      segments: [],
    };
  }

  const path: CompanyIndustryNode[] = [];
  let cursor: CompanyIndustryNode | undefined = leaf;
  while (cursor) {
    path.push(cursor);
    cursor = cursor.parentCode ? INDUSTRY_INDEX.get(cursor.parentCode) : undefined;
  }

  path.reverse();

  return {
    leaf: buildTreeNodeFromPath(path, locale),
    normalizedCode: leaf.code,
    pathCodes: path.map((node) => node.code),
    pathLabels: path.map((node) => getIndustryLabel(node, locale)),
    segments: path.map((node) => ({
      code: node.code,
      label: getIndustryLabel(node, locale),
      parentCode: node.parentCode,
    })),
  };
}

export function getIndustryLabel(nodeOrCode: CompanyIndustryNode | string, locale: LocaleCode): string {
  const node = typeof nodeOrCode === "string" ? INDUSTRY_INDEX.get(normalizeMainBusinessCode(nodeOrCode)) : nodeOrCode;
  if (!node) {
    return "";
  }

  const configuredLabel = getConfiguredIndustryLabel(node.code, locale);
  if (configuredLabel) {
    return configuredLabel;
  }

  return node.labels?.[locale] ?? node.label;
}

export function isCompanyScaleCode(value: string): value is CompanyScaleCode {
  return COMPANY_SCALE_ORDER.includes(value as CompanyScaleCode);
}

function buildIndustryTree(locale: LocaleCode): CompanyIndustryTreeNode[] {
  const roots = COMPANY_INDUSTRY_NODES.filter((node) => node.parentCode === null);
  return roots.map((node) => buildTreeNode(node, locale));
}

function buildTreeNode(node: CompanyIndustryNode, locale: LocaleCode): CompanyIndustryTreeNode {
  return {
    code: node.code,
    label: getIndustryLabel(node, locale),
    parentCode: node.parentCode,
    children: (INDUSTRY_CHILDREN.get(node.code) ?? []).map((child) => buildTreeNode(child, locale)),
  };
}

function buildTreeNodeFromPath(path: CompanyIndustryNode[], locale: LocaleCode): CompanyIndustryTreeNode {
  let current: CompanyIndustryTreeNode | null = null;

  for (let index = path.length - 1; index >= 0; index -= 1) {
    const node = path[index];
    current = {
      code: node.code,
      label: getIndustryLabel(node, locale),
      parentCode: node.parentCode,
      children:
        current && current.parentCode === node.code
          ? [current]
          : (INDUSTRY_CHILDREN.get(node.code) ?? []).map((child) => buildTreeNode(child, locale)),
    };
  }

  return current as CompanyIndustryTreeNode;
}

function buildChildrenMap(nodes: readonly CompanyIndustryNode[]) {
  const children = new Map<string, CompanyIndustryNode[]>();

  for (const node of nodes) {
    if (!node.parentCode) {
      continue;
    }

    const parentChildren = children.get(node.parentCode);
    if (parentChildren) {
      parentChildren.push(node);
    } else {
      children.set(node.parentCode, [node]);
    }
  }

  return children;
}

function getConfiguredIndustryLabel(code: string, locale: LocaleCode): string | undefined {
  // Business 行业节点来自官方统计分类，持久化和接口只认稳定 code。
  // 展示层先读 i18n catalog 里人工校准过的热门文案，确保首页/设置页这些高频路径
  // 继续使用我们已经确认过的术语；如果某个长尾节点没进 message catalog，
  // 再落到完整翻译表，只有两者都缺失时才回退官方中文源标签，避免 activate 里出现半英半中的级联。
  return getMessagesForLocale(locale).settings.options.industryTaxonomy[code] ?? COMPANY_INDUSTRY_GENERATED_LABELS[locale][code];
}
