import {
  getCompanyScaleLabel,
  normalizeCompanyScaleCode,
  resolveIndustrySelection,
} from "./company-taxonomy";
import { type LocaleCode } from "@/i18n/locales";
import { type CompanyProfileRow, type CompanyScaleCode } from "./company-profile-types";

/**
 * This helper is consumed by non-React view-model code, so the visible labels
 * stay in a small locale-keyed table instead of calling the app i18n hook.
 * Keep the table aligned with the canonical LocaleCode list when adding a new
 * language.
 */
const COMPANY_PROFILE_LABELS: Record<LocaleCode, Record<"companyName" | "mainBusiness" | "companySize", string>> = {
  "en-US": {
    companyName: "Company Name",
    mainBusiness: "Main Business",
    companySize: "Company Size",
  },
  "fr-FR": {
    companyName: "Nom de l'entreprise",
    mainBusiness: "Activité principale",
    companySize: "Taille de l'entreprise",
  },
};

export function buildCompanyProfileRows(
  profile: {
    company_name: string;
    company_scale_code: CompanyScaleCode | string;
    default_locale: LocaleCode;
    main_business_code: string;
  },
  locale: LocaleCode,
): CompanyProfileRow[] {
  const industry = resolveIndustrySelection(profile.main_business_code, locale);
  const scaleCode = normalizeCompanyScaleCode(String(profile.company_scale_code));

  return [
    { label: COMPANY_PROFILE_LABELS[locale].companyName, value: profile.company_name },
    {
      label: COMPANY_PROFILE_LABELS[locale].mainBusiness,
      value: industry.pathLabels.join(" / "),
    },
    {
      label: COMPANY_PROFILE_LABELS[locale].companySize,
      value: getCompanyScaleLabel(scaleCode || "1_10", locale),
    },
  ];
}
