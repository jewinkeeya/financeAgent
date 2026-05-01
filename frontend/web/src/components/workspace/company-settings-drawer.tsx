"use client";

import { Button, Input } from "@keeya/ui";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";

import { CompanyIndustryCascader } from "@/components/workspace/company-industry-cascader";
import { CompanyScaleSelector } from "@/components/workspace/company-scale-selector";
import { SettingsDrawer } from "@/components/workspace/settings-drawer";
import { buildSettingsDisplay } from "@/lib/settings-display";
import { SETTINGS_SECTION_META_CLASS_NAME } from "@/components/workspace/settings-theme";
import { type CompanyProfileUpdateRequest } from "@/lib/settings-api";

type CompanySettingsDrawerProps = {
  draft: CompanyProfileUpdateRequest | null;
  open: boolean;
  saving: boolean;
  onChange: (draft: CompanyProfileUpdateRequest) => void;
  onClose: () => void;
  onSave: () => void;
};

export function CompanySettingsDrawer({
  draft,
  open,
  saving,
  onChange,
  onClose,
  onSave,
}: CompanySettingsDrawerProps) {
  const locale = useLocale();
  const canSave = Boolean(
    draft?.company_name.trim() && draft?.main_business_code.trim() && draft?.company_scale_code.trim(),
  );
  const t = useTranslations("settings");
  const copy = buildSettingsDisplay(t);

  return (
    <SettingsDrawer
      description={copy.companyDrawer.description}
      iconName="companyInformation"
      open={open}
      subtitle={copy.companyInformation.sectionTitle}
      title={copy.companyDrawer.title}
      onClose={onClose}
      footer={
        <div className="flex items-center justify-end gap-3">
          <Button onClick={onClose} type="button" variant="outline">
            {copy.companyDrawer.cancel}
          </Button>
          <Button disabled={saving || !canSave} onClick={onSave} type="button">
            {saving ? copy.common.saving : copy.companyDrawer.save}
          </Button>
        </div>
      }
    >
      {draft ? (
        <div className="grid gap-4">
          <div className="grid gap-3">
            <label className="text-sm font-bold text-[color:var(--ink)]" htmlFor="company-name">
              {copy.companyInformation.companyName}
            </label>
            <Input
              className="min-h-12 bg-white"
              id="company-name"
              onChange={(event) => onChange({ ...draft, company_name: event.target.value })}
              placeholder={copy.companyInformation.companyName}
              value={draft.company_name}
            />
          </div>

          <div className="grid gap-3">
            <div className="flex items-center justify-between gap-3">
              <label className="text-sm font-bold text-[color:var(--ink)]">{copy.companyInformation.mainBusiness}</label>
              <span className={SETTINGS_SECTION_META_CLASS_NAME}>{copy.companyInformation.mainBusinessHint}</span>
            </div>
            <CompanyIndustryCascader
              // 设置页语言是前端本地偏好，不能再拿公司 profile 里的
              // `default_locale` 反向决定抽屉展示语言；否则语言切换虽然已生效，
              // 抽屉里的行业/规模控件仍会停留在旧公司默认值。
              locale={locale}
              onChange={(mainBusinessCode) => onChange({ ...draft, main_business_code: mainBusinessCode })}
              value={draft.main_business_code}
            />
          </div>

          <div className="grid gap-3">
            <div className="flex items-center justify-between gap-3">
              <label className="text-sm font-bold text-[color:var(--ink)]">{copy.companyInformation.companySize}</label>
              <span className={SETTINGS_SECTION_META_CLASS_NAME}>{copy.companyInformation.companySizeHint}</span>
            </div>
            <CompanyScaleSelector
              locale={locale}
              onChange={(companyScaleCode) => onChange({ ...draft, company_scale_code: companyScaleCode })}
              value={draft.company_scale_code}
            />
          </div>
        </div>
      ) : null}
    </SettingsDrawer>
  );
}
