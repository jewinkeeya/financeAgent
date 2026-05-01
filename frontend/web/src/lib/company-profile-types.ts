import type { LocaleCode as I18nLocaleCode } from "@/i18n/locales";

/**
 * Re-export the canonical locale union from the i18n layer so shared business
 * models never drift away from the supported translation catalog.
 */
export type LocaleCode = I18nLocaleCode;

export type CompanyScaleCode = "1_10" | "10_50" | "50_250" | "250_plus";

export type CompanyScaleOption = {
  code: CompanyScaleCode;
  label: string;
};

export type CompanySettingsProfile = {
  activation_invite_code: string | null;
  company_id: string;
  company_name: string;
  company_scale_code: CompanyScaleCode;
  consent_agreed_at: string | null;
  default_locale: LocaleCode;
  main_business_code: string;
  updated_at: string | null;
};

export type CompanyProfileRow = {
  label: string;
  value: string;
};
