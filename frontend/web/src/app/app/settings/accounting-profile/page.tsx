"use client";

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { Badge, Button, Input, cn } from "@keeya/ui";

import { SettingsGlyph } from "@/components/workspace/settings-iconography";
import { SettingsPageHeader } from "@/components/workspace/settings-page-header";
import {
  SETTINGS_ICON_ACCENT_CLASS_NAME,
  SETTINGS_PANEL_CLASS_NAME,
  SETTINGS_SECTION_TITLE_CLASS_NAME,
} from "@/components/workspace/settings-theme";
import { useAuth } from "@/auth/auth-provider";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";

import {
  buildAccountingProfileIndustryOptions,
  buildAccountingProfileReportRegimeOptions,
  buildAccountingProfileRows,
  getAccountingProfileTextLabels,
  resolveAccountingProfileIndustryType,
} from "@/lib/accounting-profile-display";
import {
  buildAccountingProfileRequest,
  canEditAccountingProfile,
  createAccountingProfileDraft,
  fetchAccountingProfile,
  type AccountingProfileDraft,
  type AccountingProfileSnapshot,
  updateAccountingProfile,
} from "@/lib/accounting-profile-api";
import type { LocaleCode } from "@/i18n/locales";

const PAGE_SHELL_CLASS_NAME = "mx-auto flex w-full max-w-[1120px] flex-col gap-4 pb-4 pt-4";

export default function AccountingProfilePage() {
  const navigate = useNavigate();
  const { authContext } = useAuth();
  const locale = useLocale() as LocaleCode;
  const t = useTranslations("settings");
  const canEdit = canEditAccountingProfile(authContext);
  const labels = getAccountingProfileTextLabels(locale);

  const [profile, setProfile] = useState<AccountingProfileSnapshot | null>(null);
  const [draft, setDraft] = useState<AccountingProfileDraft | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const industryOptions = useMemo(() => buildAccountingProfileIndustryOptions(locale), [locale]);
  const reportRegimeOptions = useMemo(() => buildAccountingProfileReportRegimeOptions(locale), [locale]);
  const summaryRows = useMemo(() => (profile ? buildAccountingProfileRows(profile, locale) : []), [locale, profile]);
  const reportRegimeLabelMap = useMemo(
    () =>
      Object.fromEntries(
        reportRegimeOptions.map((option) => [option.value, option.label]),
      ) as Record<"abrege" | "base", string>,
    [reportRegimeOptions],
  );

  useEffect(() => {
    let active = true;

    async function loadProfile() {
      setIsLoading(true);

      try {
        const nextProfile = await fetchAccountingProfile();

        if (!active) {
          return;
        }

        setProfile(nextProfile);
        setDraft(createAccountingProfileDraft(nextProfile));
        setError(null);
      } catch (loadError) {
        if (!active) {
          return;
        }

        setError(getErrorMessage(loadError, t("errors.loadSettings")));
      } finally {
        if (active) {
          setIsLoading(false);
        }
      }
    }

    void loadProfile();

    return () => {
      active = false;
    };
  }, [t]);

  async function handleSave() {
    if (!canEdit || !draft || !profile) {
      return;
    }

    setSaving(true);

    try {
      const nextProfile = await updateAccountingProfile(buildAccountingProfileRequest(draft));
      setProfile(nextProfile);
      setDraft(createAccountingProfileDraft(nextProfile));
      setError(null);
    } catch (saveError) {
      setError(getErrorMessage(saveError, t("errors.saveAccountingProfile")));
    } finally {
      setSaving(false);
    }
  }

  if (isLoading && !profile) {
    return (
      <div className={PAGE_SHELL_CLASS_NAME}>
        <SettingsPageHeader
          description={t("accountingProfilePage.description")}
          eyebrow={t("page.title")}
          title={t("accountingProfilePage.title")}
        />
        <section className={SETTINGS_PANEL_CLASS_NAME}>
          <p className="text-sm font-bold text-[color:var(--muted)]">{t("common.loading")}</p>
        </section>
      </div>
    );
  }

  if (!profile || !draft) {
    return (
      <div className={PAGE_SHELL_CLASS_NAME}>
        <SettingsPageHeader
          description={t("accountingProfilePage.description")}
          eyebrow={t("page.title")}
          title={t("accountingProfilePage.title")}
        />
        <section className="rounded-[8px] border border-rose-200 bg-rose-50/70 p-4 shadow-[var(--shadow-card)]">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <p className="text-sm font-bold text-rose-700">{error ?? t("errors.loadSettings")}</p>
            <Button onClick={() => window.location.reload()} size="sm" type="button" variant="outline">
              {t("common.retry")}
            </Button>
          </div>
        </section>
      </div>
    );
  }

  const industryStatus = resolveAccountingProfileIndustryType(profile.industry_type_raw, locale);
  const isLegacyIndustry = profile.industry_type_is_legacy || industryStatus.isLegacy;

  return (
    <div className={PAGE_SHELL_CLASS_NAME}>
      <SettingsPageHeader
        action={
          <div className="flex flex-wrap items-center gap-3">
            <Button onClick={() => navigate("/app/settings/company")} type="button" variant="outline">
              {t("accountingProfilePage.backToCompany")}
            </Button>
            <Button onClick={() => navigate("/app/settings/bank-accounts")} type="button" variant="outline">
              {t("bankAccountsPage.openPage")}
            </Button>
            {canEdit ? (
              <Button disabled={saving} onClick={() => void handleSave()} type="button">
                {saving ? t("accountingProfilePage.saving") : t("accountingProfilePage.save")}
              </Button>
            ) : (
              <Badge variant="warning">{labels.readOnly}</Badge>
            )}
          </div>
        }
        description={t("accountingProfilePage.description")}
        eyebrow={t("page.title")}
        title={t("accountingProfilePage.title")}
      />

      {error ? (
        <section className="rounded-[8px] border border-rose-200 bg-rose-50/70 p-4 shadow-[var(--shadow-card)]">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <p className="text-sm font-bold text-rose-700">{error}</p>
            <Button onClick={() => window.location.reload()} size="sm" type="button" variant="outline">
              {t("common.retry")}
            </Button>
          </div>
        </section>
      ) : null}

      <section className={SETTINGS_PANEL_CLASS_NAME}>
        <div className="flex items-center gap-2">
          <SettingsGlyph className={SETTINGS_ICON_ACCENT_CLASS_NAME} name="companyInformation" />
          <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{t("accountingProfilePage.summaryTitle")}</h2>
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-3">
          <Badge variant={profile.is_active ? "success" : "warning"}>
            {profile.is_active ? t("accountingProfilePage.statusActive") : t("accountingProfilePage.statusInactive")}
          </Badge>
          <Badge variant={canEdit ? "success" : "default"}>
            {canEdit ? labels.editable : labels.readOnly}
          </Badge>
          {isLegacyIndustry ? <Badge variant="warning">{t("accountingProfilePage.legacyIndustryBadge")}</Badge> : null}
        </div>

        <dl className="mt-4 grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {summaryRows.map((row) => (
            <div className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/45 p-4" key={row.label}>
              <dt className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">{row.label}</dt>
              <dd className="mt-2 text-sm font-extrabold text-[color:var(--ink)]">{row.value}</dd>
              {row.note ? <p className="mt-2 text-xs font-medium leading-5 text-[color:var(--muted)]">{row.note}</p> : null}
            </div>
          ))}
        </dl>

        <div className="mt-4 rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/45 p-4">
          <p className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
            {t("accountingProfilePage.lastUpdated")}
          </p>
          <p className="mt-2 text-sm font-extrabold text-[color:var(--ink)]">
            {formatTimestamp(profile.updated_at ?? null, locale, t("common.never"))}
          </p>
          <p className="mt-2 text-xs font-medium leading-5 text-[color:var(--muted)]">
            {canEdit ? t("accountingProfilePage.editableNotice") : t("accountingProfilePage.viewOnlyNotice")}
          </p>
        </div>
      </section>

      <section className={SETTINGS_PANEL_CLASS_NAME}>
        <div className="flex items-start justify-between gap-4">
          <div className="space-y-2">
            <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{t("accountingProfilePage.formTitle")}</h2>
            <p className="max-w-3xl text-sm font-medium leading-6 text-[color:var(--muted)]">
              {t("accountingProfilePage.formDescription")}
            </p>
          </div>
          {!canEdit ? <Badge variant="warning">{labels.readOnly}</Badge> : null}
        </div>

        <div className="mt-4 grid gap-5 lg:grid-cols-2">
          <Field>
            <label className={FIELD_LABEL_CLASS_NAME} htmlFor="country-code">
              {t("accountingProfilePage.countryCode")}
            </label>
            <Input
              className="min-h-12 bg-white"
              disabled={!canEdit}
              id="country-code"
              onChange={(event) => setDraft((current) => (current ? { ...current, country_code: event.target.value } : current))}
              value={draft.country_code}
            />
          </Field>

          <Field>
            <label className={FIELD_LABEL_CLASS_NAME} htmlFor="accounting-standard">
              {t("accountingProfilePage.accountingStandard")}
            </label>
            <Input
              className="min-h-12 bg-white"
              disabled={!canEdit}
              id="accounting-standard"
              onChange={(event) =>
                setDraft((current) => (current ? { ...current, accounting_standard: event.target.value } : current))
              }
              value={draft.accounting_standard}
            />
          </Field>

          <Field>
            <label className={FIELD_LABEL_CLASS_NAME} htmlFor="chart-version">
              {t("accountingProfilePage.chartVersion")}
            </label>
            <Input
              className="min-h-12 bg-white"
              disabled={!canEdit}
              id="chart-version"
              onChange={(event) => setDraft((current) => (current ? { ...current, chart_version: event.target.value } : current))}
              value={draft.chart_version}
            />
          </Field>

          <Field>
            <label className={FIELD_LABEL_CLASS_NAME} htmlFor="report-regime">
              {t("accountingProfilePage.reportRegime")}
            </label>
            <select
              className={FIELD_SELECT_CLASS_NAME}
              disabled={!canEdit}
              id="report-regime"
              value={draft.report_regime}
              onChange={(event) =>
                setDraft((current) => (current ? { ...current, report_regime: event.target.value as AccountingProfileDraft["report_regime"] } : current))
              }
            >
              {reportRegimeOptions.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </Field>

          <Field>
            <label className={FIELD_LABEL_CLASS_NAME} htmlFor="industry-type">
              {t("accountingProfilePage.industryType")}
            </label>
            <select
              className={FIELD_SELECT_CLASS_NAME}
              disabled={!canEdit}
              id="industry-type"
              value={draft.industry_type}
              onChange={(event) =>
                setDraft((current) => (current ? { ...current, industry_type: event.target.value } : current))
              }
            >
              {industryOptions.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
            {isLegacyIndustry ? (
              <p className="text-xs font-medium leading-5 text-[color:var(--muted)]">
                {t("accountingProfilePage.legacyIndustryWarning", {
                  canonical: industryStatus.label,
                  raw: profile.industry_type_raw,
                })}
              </p>
            ) : null}
          </Field>

          <Field>
            <label className={FIELD_LABEL_CLASS_NAME} htmlFor="functional-currency">
              {t("accountingProfilePage.functionalCurrency")}
            </label>
            <Input
              className="min-h-12 bg-white"
              disabled={!canEdit}
              id="functional-currency"
              onChange={(event) =>
                setDraft((current) => (current ? { ...current, functional_currency: event.target.value } : current))
              }
              value={draft.functional_currency}
            />
          </Field>

          <Field>
            <label className={FIELD_LABEL_CLASS_NAME} htmlFor="fiscal-year-start">
              {t("accountingProfilePage.fiscalYearStart")}
            </label>
            <Input
              className="min-h-12 bg-white"
              disabled={!canEdit}
              id="fiscal-year-start"
              onChange={(event) =>
                setDraft((current) => (current ? { ...current, fiscal_year_start: event.target.value } : current))
              }
              type="date"
              value={draft.fiscal_year_start}
            />
          </Field>

          <Field className="lg:col-span-2">
            <label className={FIELD_LABEL_CLASS_NAME} htmlFor="notes">
              {t("accountingProfilePage.notes")}
            </label>
            <textarea
              className={FIELD_TEXTAREA_CLASS_NAME}
              disabled={!canEdit}
              id="notes"
              onChange={(event) => setDraft((current) => (current ? { ...current, notes: event.target.value } : current))}
              rows={4}
              value={draft.notes}
            />
          </Field>

          <Field>
            <label className={FIELD_LABEL_CLASS_NAME} htmlFor="is-active">
              {t("accountingProfilePage.isActive")}
            </label>
            <select
              className={FIELD_SELECT_CLASS_NAME}
              disabled={!canEdit}
              id="is-active"
              value={draft.is_active ? "true" : "false"}
              onChange={(event) =>
                setDraft((current) => (current ? { ...current, is_active: event.target.value === "true" } : current))
              }
            >
              <option value={ACCOUNTING_PROFILE_ACTIVE_VALUE}>{t("accountingProfilePage.statusActive")}</option>
              <option value={ACCOUNTING_PROFILE_INACTIVE_VALUE}>{t("accountingProfilePage.statusInactive")}</option>
            </select>
          </Field>
        </div>

        {canEdit ? (
          <div className="mt-4 flex items-center justify-end gap-3">
            <Button disabled={saving || !draft} onClick={() => void handleSave()} type="button">
              {saving ? t("accountingProfilePage.saving") : t("accountingProfilePage.save")}
            </Button>
          </div>
        ) : null}
      </section>

      <section className={SETTINGS_PANEL_CLASS_NAME}>
        <div className="flex items-center gap-2">
          <SettingsGlyph className={SETTINGS_ICON_ACCENT_CLASS_NAME} name="page" />
          <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{t("accountingProfilePage.templateRoutingTitle")}</h2>
        </div>
        <p className="mt-3 max-w-3xl text-sm font-medium leading-6 text-[color:var(--muted)]">
          {t("accountingProfilePage.templateRoutingDescription")}
        </p>
        <div className="mt-4 grid gap-4 lg:grid-cols-2">
          <div className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/45 p-4">
            <p className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
              {labels.templateRouteEnterpriseType}
            </p>
            <p className="mt-2 text-sm font-extrabold text-[color:var(--ink)]">
              {profile.template_route_enterprise_type ?? labels.never}
            </p>
            <p className="mt-2 text-xs font-medium leading-5 text-[color:var(--muted)]">
              {profile.template_route_enterprise_type
                ? t("accountingProfilePage.templateRoutingKnown")
                : t("accountingProfilePage.templateRoutingMissing")}
            </p>
          </div>

          <div className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/45 p-4">
            <p className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
              {t("accountingProfilePage.templateRoutingExpectedReportRegime")}
            </p>
            <p className="mt-2 text-sm font-extrabold text-[color:var(--ink)]">
              {profile.template_route_expected_report_regime
                ? reportRegimeLabelMap[profile.template_route_expected_report_regime]
                : t("accountingProfilePage.templateRoutingUnknown")}
            </p>
            <p className="mt-2 text-xs font-medium leading-5 text-[color:var(--muted)]">
              {t("accountingProfilePage.templateRoutingControlledByBankAccount")}
            </p>
          </div>
        </div>

        <div className="mt-4">
          <h3 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{t("accountingProfilePage.warningsTitle")}</h3>
          <p className="mt-2 max-w-3xl text-sm font-medium leading-6 text-[color:var(--muted)]">
            {t("accountingProfilePage.warningsDescription")}
          </p>
          {profile.warnings.length ? (
            <div className="mt-4 grid gap-3">
              {profile.warnings.map((warning) => (
                <div
                  className="rounded-[8px] border border-amber-200 bg-amber-50/70 p-4"
                  key={`${warning.code}:${warning.message}`}
                >
                  <p className="text-sm font-extrabold text-amber-900">
                    {resolveWarningMessage(warning.code, warning.message, t)}
                  </p>
                </div>
              ))}
            </div>
          ) : (
            <div className="mt-4 rounded-[8px] border border-emerald-200 bg-emerald-50/70 p-4">
              <p className="text-sm font-extrabold text-emerald-800">{t("accountingProfilePage.noWarnings")}</p>
            </div>
          )}
        </div>
      </section>
    </div>
  );
}

function Field({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("grid gap-3", className)}>{children}</div>;
}

const FIELD_LABEL_CLASS_NAME = "text-sm font-bold text-[color:var(--ink)]";
const FIELD_SELECT_CLASS_NAME =
  "min-h-12 rounded-[8px] border border-[color:var(--line)] bg-white px-4 py-3 text-sm font-semibold text-[color:var(--ink)] outline-none transition focus:border-[color:var(--accent)]";
const FIELD_TEXTAREA_CLASS_NAME =
  "min-h-32 rounded-[8px] border border-[color:var(--line)] bg-white px-4 py-3 text-sm font-medium leading-6 text-[color:var(--ink)] outline-none transition placeholder:text-[color:var(--muted)] focus:border-[color:var(--accent)] disabled:bg-[color:var(--surface)]/60";
const ACCOUNTING_PROFILE_ACTIVE_VALUE = "true";
const ACCOUNTING_PROFILE_INACTIVE_VALUE = "false";

function formatTimestamp(value: string | null, locale: LocaleCode, fallback: string) {
  if (!value) {
    return fallback;
  }

  const parsed = new Date(value);

  if (Number.isNaN(parsed.getTime())) {
    return value;
  }

  return new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(parsed);
}

function getErrorMessage(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}

function resolveWarningMessage(
  warningCode: string,
  fallback: string,
  t: ReturnType<typeof useTranslations>,
) {
  switch (warningCode) {
    case "missing_enterprise_type":
      return t("accountingProfilePage.warningMissingEnterpriseType");
    case "conflicting_enterprise_type":
      return t("accountingProfilePage.warningConflictingEnterpriseType");
    case "report_regime_enterprise_type_conflict":
      return t("accountingProfilePage.warningReportRegimeConflict");
    default:
      return fallback;
  }
}
