import type { LocaleCode } from "@/i18n/locales";

export type AccountingProfileIndustryType = "generic" | "service" | "restauration" | "retail" | "production";

export type AccountingProfileRow = {
  label: string;
  note?: string;
  value: string;
};

export type AccountingProfileResolvedIndustry = {
  canonicalValue: AccountingProfileIndustryType;
  isLegacy: boolean;
  label: string;
  rawValue: string;
};

export type AccountingProfileTextLabels = {
  active: string;
  accountingStandard: string;
  chartVersion: string;
  countryCode: string;
  canonicalIndustryType: string;
  editable: string;
  fiscalYearStart: string;
  functionalCurrency: string;
  industryType: string;
  isActive: string;
  legacyIndustryWarning: string;
  never: string;
  notes: string;
  rawIndustryType: string;
  readOnly: string;
  reportRegime: string;
  templateRouteEnterpriseType: string;
  templateRouteEnterpriseTypeMissing: string;
  inactive: string;
};

export type AccountingProfileIndustryOption = {
  label: string;
  value: AccountingProfileIndustryType;
};

export type AccountingProfileReportRegimeOption = {
  label: string;
  value: "base" | "abrege";
};

const INDUSTRY_ORDER: AccountingProfileIndustryType[] = [
  "generic",
  "service",
  "restauration",
  "retail",
  "production",
];

const INDUSTRY_LABELS: Record<LocaleCode, Record<AccountingProfileIndustryType, string>> = {
  "en-US": {
    generic: "Generic",
    production: "Production / manufacturing",
    restauration: "Food service",
    retail: "Commerce / retail",
    service: "Services",
  },
  "fr-FR": {
    generic: "Générique",
    production: "Production / fabrication",
    restauration: "Restauration",
    retail: "Commerce / détail",
    service: "Services",
  },
};

const INDUSTRY_ALIASES: Record<string, AccountingProfileIndustryType> = {
  "011": "production",
  "512": "retail",
  "521": "retail",
  "522": "retail",
  "523": "retail",
  "524": "retail",
  "525": "retail",
  "526": "retail",
  "527": "retail",
  "528": "retail",
  "529": "retail",
  "61": "restauration",
  "62": "restauration",
  "621": "restauration",
  "622": "restauration",
  "623": "restauration",
  "624": "restauration",
  "629": "restauration",
  "651": "service",
  commerce: "retail",
  generic: "generic",
  production: "production",
  professional_services: "service",
  restaurant: "restauration",
  restauration: "restauration",
  retail: "retail",
  service: "service",
  services: "service",
  software_services: "service",
  unknown: "generic",
};

const REPORT_REGIME_LABELS: Record<LocaleCode, Record<"base" | "abrege", string>> = {
  "en-US": {
    abrege: "Abbreviated",
    base: "Base",
  },
  "fr-FR": {
    abrege: "Abrégé",
    base: "Base",
  },
};

const TEXT_LABELS: Record<LocaleCode, AccountingProfileTextLabels> = {
  "en-US": {
    active: "Active",
    accountingStandard: "Accounting standard",
    chartVersion: "Chart version",
    canonicalIndustryType: "Canonical industry type",
    countryCode: "Country code",
    editable: "Editable",
    fiscalYearStart: "Fiscal year start",
    functionalCurrency: "Functional currency",
    industryType: "Industry type",
    isActive: "Active flag",
    inactive: "Inactive",
    legacyIndustryWarning: "Legacy raw value {raw} will be normalized to {canonical} on save.",
    never: "Never",
    notes: "Notes",
    rawIndustryType: "Raw industry value",
    readOnly: "Read only",
    reportRegime: "Report regime",
    templateRouteEnterpriseType: "Template route enterprise type",
    templateRouteEnterpriseTypeMissing: "No bank account enterprise_type has been recorded yet.",
    // 中文注释：这里的标签只服务于前端管理页的“说明区”，不会参与后端校验。
    // 只要用户点保存，真正写回的仍是 API 约定的稳定字段值。
  },
  "fr-FR": {
    active: "Actif",
    accountingStandard: "Norme comptable",
    chartVersion: "Version du plan",
    canonicalIndustryType: "Type d'industrie canonique",
    countryCode: "Code pays",
    editable: "Modifiable",
    fiscalYearStart: "Début de l'exercice",
    functionalCurrency: "Devise fonctionnelle",
    industryType: "Type d'industrie",
    isActive: "Drapeau actif",
    inactive: "Inactif",
    legacyIndustryWarning: "La valeur héritée brute {raw} sera normalisée en {canonical} lors de l'enregistrement.",
    never: "Jamais",
    notes: "Notes",
    rawIndustryType: "Valeur brute de l'industrie",
    readOnly: "Lecture seule",
    reportRegime: "Régime de reporting",
    templateRouteEnterpriseType: "Enterprise_type de routage de modèle",
    templateRouteEnterpriseTypeMissing: "Aucun bank account enterprise_type n'a encore été enregistré.",
  },
};

export function buildAccountingProfileIndustryOptions(locale: LocaleCode): AccountingProfileIndustryOption[] {
  return INDUSTRY_ORDER.map((value) => ({
    label: INDUSTRY_LABELS[locale][value],
    value,
  }));
}

export function buildAccountingProfileReportRegimeOptions(locale: LocaleCode): AccountingProfileReportRegimeOption[] {
  return [
    { label: REPORT_REGIME_LABELS[locale].base, value: "base" },
    { label: REPORT_REGIME_LABELS[locale].abrege, value: "abrege" },
  ];
}

export function buildAccountingProfileRows(
  profile: {
    accounting_standard: string;
    chart_version: string;
    country_code: string;
    fiscal_year_start: string;
    functional_currency: string;
    industry_type_canonical?: string;
    industry_type_is_legacy?: boolean;
    industry_type_raw: string;
    is_active: boolean;
    notes: string | null;
    report_regime: "base" | "abrege";
    template_route_enterprise_type: string | null;
  },
  locale: LocaleCode,
): AccountingProfileRow[] {
  const labels = TEXT_LABELS[locale];
  const industry = resolveAccountingProfileIndustryType(profile.industry_type_raw, locale);
  const canonicalIndustryValue = normalizeAccountingProfileIndustryType(
    profile.industry_type_canonical ?? profile.industry_type_raw,
  );
  const canonicalIndustryLabel = INDUSTRY_LABELS[locale][canonicalIndustryValue];
  const industryNote = profile.industry_type_is_legacy
    ? formatTemplate(labels.legacyIndustryWarning, {
        canonical: canonicalIndustryLabel,
        raw: profile.industry_type_raw,
      })
    : undefined;

  return [
    { label: labels.countryCode, value: profile.country_code },
    { label: labels.accountingStandard, value: profile.accounting_standard },
    { label: labels.chartVersion, value: profile.chart_version },
    { label: labels.reportRegime, value: REPORT_REGIME_LABELS[locale][profile.report_regime] },
    { label: labels.industryType, note: industryNote, value: canonicalIndustryLabel },
    { label: labels.functionalCurrency, value: profile.functional_currency },
    { label: labels.fiscalYearStart, value: profile.fiscal_year_start },
    { label: labels.notes, value: profile.notes?.trim() || labels.never },
    {
      label: labels.templateRouteEnterpriseType,
      note: profile.template_route_enterprise_type ? undefined : labels.templateRouteEnterpriseTypeMissing,
      value: profile.template_route_enterprise_type ?? labels.never,
    },
    { label: labels.rawIndustryType, value: profile.industry_type_raw },
    { label: labels.canonicalIndustryType, value: canonicalIndustryValue },
    { label: labels.isActive, value: profile.is_active ? labels.active : labels.inactive },
  ];
}

export function getAccountingProfileTextLabels(locale: LocaleCode): AccountingProfileTextLabels {
  return TEXT_LABELS[locale];
}

export function resolveAccountingProfileIndustryType(
  value: string,
  locale: LocaleCode = "en-US",
): AccountingProfileResolvedIndustry {
  const rawValue = value.trim();
  const canonicalValue = normalizeAccountingProfileIndustryType(rawValue);
  const isLegacy = Boolean(rawValue) && rawValue.toLowerCase() !== canonicalValue;

  return {
    canonicalValue,
    isLegacy,
    label: INDUSTRY_LABELS[locale][canonicalValue],
    rawValue,
  };
}

export function normalizeAccountingProfileIndustryType(value: string): AccountingProfileIndustryType {
  const trimmed = value.trim();

  if (!trimmed) {
    return "generic";
  }

  return INDUSTRY_ALIASES[trimmed.toLowerCase()] ?? INDUSTRY_ALIASES[trimmed] ?? "generic";
}

function formatTemplate(template: string, values: Record<string, string>) {
  return template.replace(/\{(\w+)\}/g, (_, key: string) => values[key] ?? "");
}
