"use client";

import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Badge, Button, Input } from "@keeya/ui";

import { SettingsGlyph } from "@/components/workspace/settings-iconography";
import { SettingsPageHeader } from "@/components/workspace/settings-page-header";
import {
  SETTINGS_ICON_ACCENT_CLASS_NAME,
  SETTINGS_PANEL_CLASS_NAME,
  SETTINGS_SECTION_TITLE_CLASS_NAME,
} from "@/components/workspace/settings-theme";
import { useAuth } from "@/auth/auth-provider";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import type { LocaleCode } from "@/i18n/locales";
import {
  canManageBankAccounts,
  createBankAccount,
  fetchBankAccountSettings,
  updateBankAccount,
  type BankAccountSettingsItem,
  type BankAccountSettingsSnapshot,
} from "@/lib/bank-account-settings-api";
import {
  buildBankAccountRequest,
  createBankAccountDraft,
  createEmptyBankAccountDraft,
  isBankAccountDraftSubmittable,
  type BankAccountDraft,
} from "@/lib/bank-account-settings-form";
import {
  formatEnterpriseTypeLabel,
  formatReportRegimeLabel,
  resolveBankAccountWarningMessage,
} from "@/lib/bank-account-settings-display";

const PAGE_SHELL_CLASS_NAME = "mx-auto flex w-full max-w-[1180px] flex-col gap-4 pb-4 pt-4";
const PAGE_ICON_NAME = "page" as const;
const FIELD_LABEL_CLASS_NAME = "text-sm font-bold text-[color:var(--ink)]";
const FIELD_SELECT_CLASS_NAME =
  "min-h-12 rounded-[8px] border border-[color:var(--line)] bg-white px-4 py-3 text-sm font-semibold text-[color:var(--ink)] outline-none transition focus:border-[color:var(--accent)]";

export default function BankAccountsPage() {
  const navigate = useNavigate();
  const { authContext } = useAuth();
  const locale = useLocale() as LocaleCode;
  const t = useTranslations("settings");
  const canManage = canManageBankAccounts(authContext);

  const [snapshot, setSnapshot] = useState<BankAccountSettingsSnapshot | null>(null);
  const [draft, setDraft] = useState<BankAccountDraft>(createEmptyBankAccountDraft);
  const [editingAccountId, setEditingAccountId] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const warningCount = snapshot?.routing_summary.warnings.length ?? 0;
  const isEditing = Boolean(editingAccountId);

  useEffect(() => {
    let active = true;

    async function loadSnapshot() {
      setIsLoading(true);

      try {
        const nextSnapshot = await fetchBankAccountSettings();

        if (!active) {
          return;
        }

        setSnapshot(nextSnapshot);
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

    void loadSnapshot();

    return () => {
      active = false;
    };
  }, [t]);

  const enterpriseTypeOptions = useMemo(
    () => [
      { label: t("bankAccountsPage.enterpriseTypeOptions.unknown"), value: "" },
      { label: t("bankAccountsPage.enterpriseTypeOptions.micro"), value: "micro" },
      { label: t("bankAccountsPage.enterpriseTypeOptions.petite"), value: "petite" },
      { label: t("bankAccountsPage.enterpriseTypeOptions.moyenne"), value: "moyenne" },
      { label: t("bankAccountsPage.enterpriseTypeOptions.grande"), value: "grande" },
    ],
    [t],
  );

  function handleStartCreate() {
    setEditingAccountId(null);
    setDraft(createEmptyBankAccountDraft());
  }

  function handleEdit(account: BankAccountSettingsItem) {
    // 中文注释：编辑时必须从当前列表快照重建 draft，
    // 这样页面始终编辑的是服务端刚返回的 bank_accounts 真相源，而不是陈旧本地副本。
    setEditingAccountId(account.id);
    setDraft(createBankAccountDraft(account));
  }

  async function handleSave() {
    if (!canManage || !isBankAccountDraftSubmittable(draft)) {
      return;
    }

    setSaving(true);

    try {
      const request = buildBankAccountRequest(draft);
      const nextSnapshot = editingAccountId
        ? await updateBankAccount(editingAccountId, request)
        : await createBankAccount(request);
      setSnapshot(nextSnapshot);
      setEditingAccountId(null);
      setDraft(createEmptyBankAccountDraft());
      setError(null);
    } catch (saveError) {
      setError(getErrorMessage(saveError, t("errors.saveCompany")));
    } finally {
      setSaving(false);
    }
  }

  if (isLoading && !snapshot) {
    return (
      <div className={PAGE_SHELL_CLASS_NAME}>
        <SettingsPageHeader
          description={t("bankAccountsPage.description")}
          eyebrow={t("page.title")}
          title={t("bankAccountsPage.title")}
        />
        <section className={SETTINGS_PANEL_CLASS_NAME}>
          <p className="text-sm font-bold text-[color:var(--muted)]">{t("common.loading")}</p>
        </section>
      </div>
    );
  }

  if (!snapshot) {
    return (
      <div className={PAGE_SHELL_CLASS_NAME}>
        <SettingsPageHeader
          description={t("bankAccountsPage.description")}
          eyebrow={t("page.title")}
          title={t("bankAccountsPage.title")}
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

  return (
    <div className={PAGE_SHELL_CLASS_NAME}>
      <SettingsPageHeader
        action={
          <div className="flex flex-wrap items-center gap-3">
            <Button onClick={() => navigate("/app/settings/company")} type="button" variant="outline">
              {t("bankAccountsPage.backToCompany")}
            </Button>
            <Button onClick={() => navigate("/app/settings/accounting-profile")} type="button" variant="outline">
              {t("bankAccountsPage.openAccountingProfile")}
            </Button>
          </div>
        }
        description={t("bankAccountsPage.description")}
        eyebrow={t("page.title")}
        title={t("bankAccountsPage.title")}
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
        <SectionIntro
          description={t("bankAccountsPage.overviewDescription")}
          iconName={PAGE_ICON_NAME}
          title={t("bankAccountsPage.overviewTitle")}
        />

        <div className="mt-4 grid gap-4 md:grid-cols-2 xl:grid-cols-4">
          <SummaryCard label={t("bankAccountsPage.totalAccounts")} value={snapshot.routing_summary.account_count} />
          <SummaryCard
            label={t("bankAccountsPage.templateRouteEnterpriseType")}
            value={formatEnterpriseTypeLabel(t, snapshot.routing_summary.template_route_enterprise_type)}
          />
          <SummaryCard
            label={t("bankAccountsPage.expectedReportRegime")}
            value={formatReportRegimeLabel(t, snapshot.routing_summary.template_route_expected_report_regime)}
          />
          <SummaryCard label={t("bankAccountsPage.warningCount")} value={String(warningCount)} />
        </div>
      </section>

      <section className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_360px]">
        <div className={SETTINGS_PANEL_CLASS_NAME}>
          <SectionIntro
            description={t("bankAccountsPage.formDescription")}
            iconName={PAGE_ICON_NAME}
            title={isEditing ? t("bankAccountsPage.editFormTitle") : t("bankAccountsPage.createFormTitle")}
          />

          <div className="mt-4 grid gap-5 lg:grid-cols-2">
            <div className="grid gap-3">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="bank-account-display-name">
                {t("bankAccountsPage.displayName")}
              </label>
              <Input
                className="min-h-12 bg-white"
                id="bank-account-display-name"
                onChange={(event) =>
                  setDraft((currentDraft) => ({ ...currentDraft, display_name: event.target.value }))
                }
                placeholder={t("bankAccountsPage.displayNamePlaceholder")}
                value={draft.display_name}
              />
            </div>

            <div className="grid gap-3">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="bank-account-country-code">
                {t("bankAccountsPage.countryCode")}
              </label>
              <Input
                className="min-h-12 bg-white"
                id="bank-account-country-code"
                maxLength={2}
                onChange={(event) =>
                  setDraft((currentDraft) => ({ ...currentDraft, country_code: event.target.value.toUpperCase() }))
                }
                placeholder={t("bankAccountsPage.countryCodePlaceholder")}
                value={draft.country_code}
              />
            </div>

            <div className="grid gap-3 lg:col-span-2">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="bank-account-enterprise-type">
                {t("bankAccountsPage.enterpriseType")}
              </label>
              <select
                className={FIELD_SELECT_CLASS_NAME}
                id="bank-account-enterprise-type"
                value={draft.enterprise_type}
                onChange={(event) =>
                  setDraft((currentDraft) => ({
                    ...currentDraft,
                    enterprise_type: event.target.value as BankAccountDraft["enterprise_type"],
                  }))
                }
              >
                {enterpriseTypeOptions.map((option) => (
                  <option key={option.value || "unknown"} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
              <p className="text-xs font-medium leading-5 text-[color:var(--muted)]">
                {t("bankAccountsPage.enterpriseTypeHint")}
              </p>
            </div>
          </div>

          <div className="mt-4 flex flex-wrap items-center justify-end gap-3">
            <Button onClick={handleStartCreate} type="button" variant="outline">
              {t("bankAccountsPage.resetDraft")}
            </Button>
            <Button
              disabled={!canManage || saving || !isBankAccountDraftSubmittable(draft)}
              onClick={() => void handleSave()}
              type="button"
            >
              {saving
                ? t("bankAccountsPage.saving")
                : isEditing
                  ? t("bankAccountsPage.updateAccount")
                  : t("bankAccountsPage.createAccount")}
            </Button>
          </div>
        </div>

        <aside className={SETTINGS_PANEL_CLASS_NAME}>
          <SectionIntro
            description={t("bankAccountsPage.warningDescription")}
            iconName={PAGE_ICON_NAME}
            title={t("bankAccountsPage.warningTitle")}
          />

          <div className="mt-4 grid gap-3">
            <InfoBlock
              label={t("bankAccountsPage.currentReportRegime")}
              value={formatReportRegimeLabel(t, snapshot.routing_summary.report_regime)}
            />
            {snapshot.routing_summary.warnings.length ? (
              snapshot.routing_summary.warnings.map((warning) => (
                <article
                  className="rounded-[8px] border border-amber-200 bg-amber-50/70 p-4"
                  key={`${warning.code}:${warning.message}`}
                >
                  <Badge variant="warning">{t("bankAccountsPage.warningBadge")}</Badge>
                  <p className="mt-3 text-sm font-bold leading-6 text-amber-900">
                    {resolveBankAccountWarningMessage(t, warning.code, warning.message)}
                  </p>
                </article>
              ))
            ) : (
              <article className="rounded-[8px] border border-emerald-200 bg-emerald-50/70 p-4">
                <Badge variant="success">{t("bankAccountsPage.warningClearBadge")}</Badge>
                <p className="mt-3 text-sm font-bold leading-6 text-emerald-900">
                  {t("bankAccountsPage.noWarnings")}
                </p>
              </article>
            )}
          </div>
        </aside>
      </section>

      <section className={SETTINGS_PANEL_CLASS_NAME}>
        <SectionIntro
          description={t("bankAccountsPage.accountsDescription")}
          iconName={PAGE_ICON_NAME}
          title={t("bankAccountsPage.accountsTitle")}
        />

        {snapshot.accounts.length ? (
          <div className="mt-4 overflow-x-auto">
            <table className="min-w-full divide-y divide-[color:var(--line)] text-sm">
              <thead>
                <tr className="text-left text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
                  <th className="pb-3 pr-4">{t("bankAccountsPage.table.displayName")}</th>
                  <th className="pb-3 pr-4">{t("bankAccountsPage.table.enterpriseType")}</th>
                  <th className="pb-3 pr-4">{t("bankAccountsPage.table.countryCode")}</th>
                  <th className="pb-3 pr-4">{t("bankAccountsPage.table.updatedAt")}</th>
                  <th className="pb-3">{t("bankAccountsPage.table.actions")}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[color:var(--line)]">
                {snapshot.accounts.map((account) => (
                  <tr className="align-top" key={account.id}>
                    <td className="py-4 pr-4">
                      <div className="space-y-1">
                        <p className="font-extrabold text-[color:var(--ink)]">{account.display_name}</p>
                        <p className="font-medium text-[color:var(--muted)]">{account.id}</p>
                      </div>
                    </td>
                    <td className="py-4 pr-4 font-medium text-[color:var(--muted)]">
                      {formatEnterpriseTypeLabel(t, account.enterprise_type)}
                    </td>
                    <td className="py-4 pr-4 font-medium text-[color:var(--muted)]">{account.country_code}</td>
                    <td className="py-4 pr-4 font-medium text-[color:var(--muted)]">
                      {formatTimestamp(account.updated_at, locale, t("common.never"))}
                    </td>
                    <td className="py-4">
                      <Button onClick={() => handleEdit(account)} size="sm" type="button" variant="outline">
                        {t("bankAccountsPage.editAccount")}
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="mt-4 rounded-[8px] border border-dashed border-[color:var(--line)] bg-[color:var(--surface)]/40 p-5">
            <p className="text-sm font-extrabold text-[color:var(--ink)]">{t("bankAccountsPage.emptyTitle")}</p>
            <p className="mt-2 text-sm font-medium leading-6 text-[color:var(--muted)]">
              {t("bankAccountsPage.emptyDescription")}
            </p>
          </div>
        )}
      </section>
    </div>
  );
}

function SectionIntro({
  description,
  iconName,
  title,
}: {
  description: string;
  iconName: "page";
  title: string;
}) {
  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2">
        <SettingsGlyph className={SETTINGS_ICON_ACCENT_CLASS_NAME} name={iconName} />
        <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{title}</h2>
      </div>
      <p className="max-w-3xl text-sm font-medium leading-6 text-[color:var(--muted)]">{description}</p>
    </div>
  );
}

function SummaryCard({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/45 p-4">
      <p className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">{label}</p>
      <p className="mt-3 text-2xl font-black text-[color:var(--ink)]">{value}</p>
    </div>
  );
}

function InfoBlock({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-[8px] bg-[color:var(--surface)]/50 p-4">
      <p className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">{label}</p>
      <p className="mt-2 text-sm font-medium leading-6 text-[color:var(--ink)]">{value}</p>
    </div>
  );
}

function formatTimestamp(value: string | null | undefined, locale: LocaleCode, fallback: string) {
  if (!value) {
    return fallback;
  }

  const parsedDate = new Date(value);

  if (Number.isNaN(parsedDate.getTime())) {
    return value;
  }

  return new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(parsedDate);
}

function getErrorMessage(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}
