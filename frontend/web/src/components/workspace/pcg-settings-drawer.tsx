"use client";

import { Button, Input } from "@keeya/ui";

import { SettingsDrawer } from "@/components/workspace/settings-drawer";
import type { PcgCategoryDraft } from "@/lib/pcg-settings-form";

type PcgSettingsDrawerProps = {
  draft: PcgCategoryDraft | null;
  mode: "create" | "edit";
  open: boolean;
  saving: boolean;
  saveEnabled: boolean;
  t: (key: string) => string;
  onChange: (draft: PcgCategoryDraft) => void;
  onClose: () => void;
  onSave: () => void;
};

const FIELD_LABEL_CLASS_NAME = "text-sm font-bold text-[color:var(--ink)]";
const FIELD_HELPER_CLASS_NAME = "text-xs font-medium text-[color:var(--muted)]";
const NATIVE_FIELD_CLASS_NAME =
  "min-h-12 rounded-[8px] border border-[color:var(--line)] bg-white px-4 py-3 text-sm font-medium text-[color:var(--ink)] outline-none transition focus:border-[color:var(--accent)] focus:ring-2 focus:ring-[color:var(--accent)]/20";

export function PcgSettingsDrawer({
  draft,
  mode,
  open,
  saving,
  saveEnabled,
  t,
  onChange,
  onClose,
  onSave,
}: PcgSettingsDrawerProps) {
  const title = mode === "create" ? t("pcgDrawer.createTitle") : t("pcgDrawer.editTitle");
  const saveLabel = mode === "create" ? t("pcgDrawer.saveCreate") : t("pcgDrawer.saveUpdate");
  const description =
    mode === "create" ? t("pcgDrawer.descriptionCreate") : t("pcgDrawer.descriptionEdit");

  return (
    <SettingsDrawer
      description={description}
      iconName="companyInformation"
      open={open}
      subtitle={t("pcgPage.title")}
      title={title}
      onClose={onClose}
      footer={
        <div className="flex items-center justify-end gap-3">
          <Button onClick={onClose} type="button" variant="outline">
            {t("common.cancel")}
          </Button>
          <Button disabled={saving || !saveEnabled} onClick={onSave} type="button">
            {saving ? t("common.saving") : saveLabel}
          </Button>
        </div>
      }
    >
      {draft ? (
        <div className="grid gap-4">
          <div className="grid gap-5 sm:grid-cols-2">
            <div className="grid gap-3">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="pcg-code">
                {t("pcgDrawer.pcgCode")}
              </label>
              <Input
                className="min-h-12 bg-white"
                disabled={mode === "edit"}
                id="pcg-code"
                onChange={(event) => onChange({ ...draft, pcg_code: event.target.value })}
                placeholder={t("pcgDrawer.pcgCode")}
                value={draft.pcg_code}
              />
            </div>

            <div className="grid gap-3">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="pcg-class">
                {t("pcgDrawer.pcgClass")}
              </label>
              <select
                className={NATIVE_FIELD_CLASS_NAME}
                id="pcg-class"
                onChange={(event) => onChange({ ...draft, pcg_class: Number(event.target.value) })}
                value={String(draft.pcg_class)}
              >
                {[1, 2, 3, 4, 5, 6, 7].map((pcgClass) => (
                  <option key={pcgClass} value={pcgClass}>
                    {pcgClass}
                  </option>
                ))}
              </select>
            </div>

            <div className="grid gap-3">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="pcg-accounting-standard">
                {t("pcgDrawer.accountingStandard")}
              </label>
              <Input
                className="min-h-12 bg-white"
                id="pcg-accounting-standard"
                onChange={(event) => onChange({ ...draft, accounting_standard: event.target.value })}
                placeholder={t("pcgDrawer.accountingStandard")}
                value={draft.accounting_standard}
              />
            </div>

            <div className="grid gap-3">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="pcg-chart-version">
                {t("pcgDrawer.chartVersion")}
              </label>
              <Input
                className="min-h-12 bg-white"
                id="pcg-chart-version"
                onChange={(event) => onChange({ ...draft, chart_version: event.target.value })}
                placeholder={t("pcgDrawer.chartVersion")}
                value={draft.chart_version}
              />
            </div>
          </div>

          <div className="grid gap-5 sm:grid-cols-2">
            <TextField
              id="pcg-label-fr"
              label={t("pcgDrawer.labelFr")}
              value={draft.label_fr}
              onChange={(value) => onChange({ ...draft, label_fr: value })}
            />
            <TextField
              id="pcg-label-en"
              label={t("pcgDrawer.labelEn")}
              value={draft.label_en}
              onChange={(value) => onChange({ ...draft, label_en: value })}
            />
            <TextField
              id="pcg-label-zh"
              label={t("pcgDrawer.labelZh")}
              value={draft.label_zh}
              onChange={(value) => onChange({ ...draft, label_zh: value })}
            />
            <TextField
              id="pcg-display-name-sme"
              label={t("pcgDrawer.displayNameSme")}
              value={draft.display_name_sme}
              onChange={(value) => onChange({ ...draft, display_name_sme: value })}
            />
            <TextField
              id="pcg-display-name-fr"
              label={t("pcgDrawer.displayNameFr")}
              value={draft.display_name_fr}
              onChange={(value) => onChange({ ...draft, display_name_fr: value })}
            />
            <TextField
              id="pcg-display-name-en"
              label={t("pcgDrawer.displayNameEn")}
              value={draft.display_name_en}
              onChange={(value) => onChange({ ...draft, display_name_en: value })}
            />
            <TextField
              id="pcg-display-name-zh"
              label={t("pcgDrawer.displayNameZh")}
              value={draft.display_name_zh}
              onChange={(value) => onChange({ ...draft, display_name_zh: value })}
            />
            <div className="grid gap-3">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="pcg-balance-direction">
                {t("pcgDrawer.balanceDirection")}
              </label>
              <select
                className={NATIVE_FIELD_CLASS_NAME}
                id="pcg-balance-direction"
                onChange={(event) =>
                  onChange({
                    ...draft,
                    balance_direction: event.target.value as PcgCategoryDraft["balance_direction"],
                  })
                }
                value={draft.balance_direction}
              >
                <option value="">{t("pcgDrawer.balanceDirectionNone")}</option>
                <option value="DEBIT">{t("pcgDrawer.balanceDirectionDebit")}</option>
                <option value="CREDIT">{t("pcgDrawer.balanceDirectionCredit")}</option>
                <option value="MIXED">{t("pcgDrawer.balanceDirectionMixed")}</option>
              </select>
              <p className={FIELD_HELPER_CLASS_NAME}>{t("pcgDrawer.balanceDirectionHint")}</p>
            </div>
          </div>

          <div className="grid gap-5 sm:grid-cols-2">
            <TextField
              id="pcg-report-bucket"
              label={t("pcgDrawer.reportBucket")}
              value={draft.report_bucket}
              onChange={(value) => onChange({ ...draft, report_bucket: value })}
            />
            <TextField
              id="pcg-icon"
              label={t("pcgDrawer.icon")}
              value={draft.icon}
              onChange={(value) => onChange({ ...draft, icon: value })}
            />
            <TextField
              id="pcg-color"
              label={t("pcgDrawer.color")}
              value={draft.color}
              onChange={(value) => onChange({ ...draft, color: value })}
            />
            <div className="grid gap-3">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="pcg-industry-scope">
                {t("pcgDrawer.industryScope")}
              </label>
              <Input
                className="min-h-12 bg-white"
                id="pcg-industry-scope"
                onChange={(event) => onChange({ ...draft, industry_scope_input: event.target.value })}
                placeholder={t("pcgDrawer.industryScopePlaceholder")}
                value={draft.industry_scope_input}
              />
              <p className={FIELD_HELPER_CLASS_NAME}>{t("pcgDrawer.industryScopeHint")}</p>
            </div>
          </div>

          <div className="grid gap-5">
            <div className="grid gap-3">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="pcg-legal-ref">
                {t("pcgDrawer.legalRef")}
              </label>
              <textarea
                className={NATIVE_FIELD_CLASS_NAME + " min-h-[112px] resize-y"}
                id="pcg-legal-ref"
                onChange={(event) => onChange({ ...draft, legal_ref: event.target.value })}
                placeholder={t("pcgDrawer.legalRef")}
                value={draft.legal_ref}
              />
            </div>

            <div className="grid gap-4 rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/40 p-4">
              {/* 这里用原生 checkbox，而不是再复制一套 switch 组件。
                  共享 UI 包目前没有 switch/checkbox 基础件，维护页只需要稳定表达
                  布尔配置，不值得在这个任务里额外扩展一层共享组件协议。 */}
              <BooleanField
                checked={draft.needs_invoice}
                description={t("pcgDrawer.needsInvoiceHint")}
                id="pcg-needs-invoice"
                label={t("pcgDrawer.needsInvoice")}
                onChange={(checked) => onChange({ ...draft, needs_invoice: checked })}
              />
              <BooleanField
                checked={draft.allow_manual_classification}
                description={t("pcgDrawer.allowManualClassificationHint")}
                id="pcg-allow-manual"
                label={t("pcgDrawer.allowManualClassification")}
                onChange={(checked) => onChange({ ...draft, allow_manual_classification: checked })}
              />
              <BooleanField
                checked={draft.is_active}
                description={t("pcgDrawer.isActiveHint")}
                id="pcg-is-active"
                label={t("pcgDrawer.isActive")}
                onChange={(checked) => onChange({ ...draft, is_active: checked })}
              />
            </div>
          </div>
        </div>
      ) : null}
    </SettingsDrawer>
  );
}

function TextField({
  id,
  label,
  value,
  onChange,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <div className="grid gap-3">
      <label className={FIELD_LABEL_CLASS_NAME} htmlFor={id}>
        {label}
      </label>
      <Input
        className="min-h-12 bg-white"
        id={id}
        onChange={(event) => onChange(event.target.value)}
        placeholder={label}
        value={value}
      />
    </div>
  );
}

function BooleanField({
  checked,
  description,
  id,
  label,
  onChange,
}: {
  checked: boolean;
  description: string;
  id: string;
  label: string;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="flex items-start gap-3" htmlFor={id}>
      <input
        checked={checked}
        className="mt-1 h-4 w-4 rounded border-[color:var(--line)] text-[color:var(--accent)]"
        id={id}
        onChange={(event) => onChange(event.target.checked)}
        type="checkbox"
      />
      <span className="grid gap-1">
        <span className={FIELD_LABEL_CLASS_NAME}>{label}</span>
        <span className={FIELD_HELPER_CLASS_NAME}>{description}</span>
      </span>
    </label>
  );
}
