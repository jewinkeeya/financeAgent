"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Button, Input, cn } from "@keeya/ui";

import { MemoryRulesDrawer } from "@/components/workspace/memory-rules-drawer";
import { SettingsGlyph } from "@/components/workspace/settings-iconography";
import {
  SettingsPageShell,
  SettingsStatusPanel,
} from "@/components/workspace/settings-page-shell";
import {
  SETTINGS_ICON_ACCENT_CLASS_NAME,
  SETTINGS_OPTION_ACTIVE_CLASS_NAME,
  SETTINGS_OPTION_INACTIVE_CLASS_NAME,
  SETTINGS_PANEL_CLASS_NAME,
  SETTINGS_SECTION_TITLE_CLASS_NAME,
} from "@/components/workspace/settings-theme";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import type { LocaleCode } from "@/i18n/locales";
import {
  archiveMemoryRule,
  createMemoryRule,
  fetchMemoryRuleDetail,
  fetchMemoryRules,
  reactivateMemoryRule,
  toMemoryRuleListItem,
  updateMemoryRule,
  type MemoryRule,
  type MemoryRuleListItem,
} from "@/lib/memory-rules-api";
import {
  buildMemoryRulePayload,
  countMemoryRuleStatus,
  createEmptyMemoryRuleDraft,
  createMemoryRuleDraft,
  filterMemoryRules,
  isMemoryRuleDraftSubmittable,
  type MemoryRuleDraft,
  type MemoryRuleStatusFilter,
} from "@/lib/memory-rules-form";

export default function RulesManagementPage() {
  const navigate = useNavigate();
  const locale = useLocale() as LocaleCode;
  const t = useTranslations("settings");
  const mountedRef = useRef(true);

  const [rules, setRules] = useState<MemoryRuleListItem[] | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<MemoryRuleStatusFilter>("all");
  const [drawerMode, setDrawerMode] = useState<"create" | "edit">("create");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerLoading, setDrawerLoading] = useState(false);
  const [draft, setDraft] = useState<MemoryRuleDraft | null>(null);
  const [editingRule, setEditingRule] = useState<MemoryRule | null>(null);
  const [saving, setSaving] = useState(false);
  const [lifecycleSlug, setLifecycleSlug] = useState<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    void loadRules();
  }, []);

  const filteredRules = useMemo(
    () =>
      filterMemoryRules(rules ?? [], {
        query,
        status: statusFilter,
      }),
    [query, rules, statusFilter],
  );
  const summary = useMemo(() => countMemoryRuleStatus(rules ?? []), [rules]);
  const saveEnabled = draft ? isMemoryRuleDraftSubmittable(draft) : false;

  async function loadRules() {
    setIsLoading(true);

    try {
      // 中文注释：管理面必须一次看到 active + archived 两类规则，
      // 这样生命周期操作后才能在同一页完成核对，不需要来回切换服务端视图。
      const response = await fetchMemoryRules();

      if (!mountedRef.current) {
        return;
      }

      setRules(response.items);
      setError(null);
    } catch (loadError) {
      if (!mountedRef.current) {
        return;
      }

      setError(getErrorMessage(loadError, t("errors.loadSettings")));
    } finally {
      if (mountedRef.current) {
        setIsLoading(false);
      }
    }
  }

  function openCreateDrawer() {
    setDrawerMode("create");
    setEditingRule(null);
    setDraft(createEmptyMemoryRuleDraft());
    setDrawerLoading(false);
    setDrawerOpen(true);
  }

  async function openEditDrawer(slug: string) {
    setDrawerMode("edit");
    setEditingRule(null);
    setDraft(null);
    setDrawerOpen(true);
    setDrawerLoading(true);

    try {
      const response = await fetchMemoryRuleDetail(slug);

      if (!mountedRef.current) {
        return;
      }

      setEditingRule(response.rule);
      setDraft(createMemoryRuleDraft(response.rule));
      setError(null);
    } catch (detailError) {
      if (!mountedRef.current) {
        return;
      }

      setDrawerOpen(false);
      setError(getErrorMessage(detailError, t("errors.loadSettings")));
    } finally {
      if (mountedRef.current) {
        setDrawerLoading(false);
      }
    }
  }

  function closeDrawer() {
    setDrawerOpen(false);
    setDrawerLoading(false);
    setEditingRule(null);
    setDraft(null);
  }

  async function handleSave() {
    if (!draft) {
      return;
    }

    setSaving(true);

    try {
      const payload = buildMemoryRulePayload(draft);
      const response =
        drawerMode === "create"
          ? await createMemoryRule(payload)
          : await updateMemoryRule(editingRule?.slug ?? "", payload);

      if (!mountedRef.current) {
        return;
      }

      setRules((currentRules) => upsertRuleListItem(currentRules ?? [], response.rule));
      setError(null);
      closeDrawer();
    } catch (saveError) {
      if (!mountedRef.current) {
        return;
      }

      setError(getErrorMessage(saveError, t("errors.saveCompany")));
    } finally {
      if (mountedRef.current) {
        setSaving(false);
      }
    }
  }

  async function handleLifecycle(
    slug: string,
    action: "archive" | "reactivate",
  ) {
    setLifecycleSlug(slug);

    try {
      const response =
        action === "archive"
          ? await archiveMemoryRule(slug)
          : await reactivateMemoryRule(slug);

      if (!mountedRef.current) {
        return;
      }

      setRules((currentRules) => upsertRuleListItem(currentRules ?? [], response.rule));
      setError(null);
    } catch (mutationError) {
      if (!mountedRef.current) {
        return;
      }

      setError(getErrorMessage(mutationError, t("errors.loadSettings")));
    } finally {
      if (mountedRef.current) {
        setLifecycleSlug(null);
      }
    }
  }

  if (isLoading && !rules) {
    return (
      <SettingsPageShell
        action={
          <Button onClick={() => navigate("/app/settings/company")} type="button" variant="outline">
            {t("rulesPage.backToCompany")}
          </Button>
        }
        description={t("rulesPage.description")}
        eyebrow={t("page.title")}
        title={t("rulesPage.title")}
      >
        <section className={SETTINGS_PANEL_CLASS_NAME}>
          <p className="text-sm font-bold text-[color:var(--muted)]">{t("common.loading")}</p>
        </section>
      </SettingsPageShell>
    );
  }

  return (
    <SettingsPageShell
      action={
        <div className="flex flex-wrap items-center gap-3">
          <Button onClick={() => navigate("/app/settings/company")} type="button" variant="outline">
            {t("rulesPage.backToCompany")}
          </Button>
          <Button onClick={openCreateDrawer} type="button">
            {t("rulesPage.createRule")}
          </Button>
        </div>
      }
      description={t("rulesPage.description")}
      eyebrow={t("page.title")}
      title={t("rulesPage.title")}
    >
      {error ? (
        <SettingsStatusPanel
          actionLabel={t("common.retry")}
          message={error}
          onAction={() => void loadRules()}
        />
      ) : null}

      <section className={SETTINGS_PANEL_CLASS_NAME}>
        <div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
          <div className="grid gap-2">
            <div className="flex items-center gap-2">
              <SettingsGlyph className={SETTINGS_ICON_ACCENT_CLASS_NAME} name="page" />
              <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{t("rulesPage.entryTitle")}</h2>
            </div>
            <p className="max-w-3xl text-sm font-medium leading-6 text-[color:var(--muted)]">
              {t("rulesPage.entryDescription")}
            </p>
          </div>

          <div className="grid w-full gap-3 sm:max-w-[420px]">
            <label className="text-sm font-bold text-[color:var(--ink)]" htmlFor="memory-rule-search">
              {t("rulesPage.searchLabel")}
            </label>
            <Input
              className="min-h-12 bg-white"
              id="memory-rule-search"
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t("rulesPage.searchPlaceholder")}
              value={query}
            />
          </div>
        </div>

        <div className="mt-4 grid gap-3 sm:grid-cols-3">
          <SummaryCard label={t("rulesPage.totalRules")} value={summary.total} />
          <SummaryCard label={t("rulesPage.activeRules")} value={summary.active} />
          <SummaryCard label={t("rulesPage.archivedRules")} value={summary.archived} />
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-3">
          <FilterChip
            active={statusFilter === "all"}
            label={t("rulesPage.statusAll")}
            onClick={() => setStatusFilter("all")}
          />
          <FilterChip
            active={statusFilter === "active"}
            label={t("rulesPage.statusActive")}
            onClick={() => setStatusFilter("active")}
          />
          <FilterChip
            active={statusFilter === "archived"}
            label={t("rulesPage.statusArchived")}
            onClick={() => setStatusFilter("archived")}
          />
        </div>
      </section>

      <section className={SETTINGS_PANEL_CLASS_NAME}>
        <div className="hidden gap-3 border-b border-[color:var(--line)] pb-4 md:grid md:grid-cols-[1.8fr_120px_220px_160px_150px]">
          <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
            {t("rulesPage.counterpartyAndRule")}
          </span>
          <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
            {t("rulesPage.targetPcg")}
          </span>
          <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
            {t("rulesPage.scopeAndStatus")}
          </span>
          <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
            {t("rulesPage.updatedAt")}
          </span>
          <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
            {t("rulesPage.actions")}
          </span>
        </div>

        {filteredRules.length ? (
          <div className="divide-y divide-[color:var(--line)]">
            {filteredRules.map((item) => (
              <RuleRow
                item={item}
                key={item.slug}
                locale={locale}
                t={t}
                busy={saving || drawerLoading || lifecycleSlug === item.slug}
                onArchive={() => void handleLifecycle(item.slug, "archive")}
                onEdit={() => void openEditDrawer(item.slug)}
                onReactivate={() => void handleLifecycle(item.slug, "reactivate")}
              />
            ))}
          </div>
        ) : (
          <div className="grid gap-2 py-4">
            <p className="text-base font-extrabold text-[color:var(--ink)]">{t("rulesPage.emptyTitle")}</p>
            <p className="max-w-2xl text-sm font-medium leading-6 text-[color:var(--muted)]">
              {t("rulesPage.emptyDescription")}
            </p>
          </div>
        )}
      </section>

      <MemoryRulesDrawer
        detailMeta={
          editingRule
            ? {
                hitCount: editingRule.hit_count,
                status: editingRule.status,
              }
            : null
        }
        draft={draft}
        loading={drawerLoading}
        mode={drawerMode}
        open={drawerOpen}
        saveEnabled={saveEnabled}
        saving={saving}
        t={t}
        onChange={setDraft}
        onClose={closeDrawer}
        onSave={() => void handleSave()}
      />
    </SettingsPageShell>
  );
}

function SummaryCard({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/45 p-4">
      <p className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
        {label}
      </p>
      <p className="mt-3 text-3xl font-extrabold text-[color:var(--ink)]">{value}</p>
    </div>
  );
}

function FilterChip({
  active,
  label,
  onClick,
}: {
  active: boolean;
  label: string;
  onClick: () => void;
}) {
  return (
    <button
      className={cn(
        "rounded-full border px-4 py-2 text-sm font-bold transition",
        active ? SETTINGS_OPTION_ACTIVE_CLASS_NAME : SETTINGS_OPTION_INACTIVE_CLASS_NAME,
      )}
      onClick={onClick}
      type="button"
    >
      {label}
    </button>
  );
}

function RuleRow({
  item,
  locale,
  t,
  busy,
  onArchive,
  onEdit,
  onReactivate,
}: {
  item: MemoryRuleListItem;
  locale: LocaleCode;
  t: (key: string) => string;
  busy: boolean;
  onArchive: () => void;
  onEdit: () => void;
  onReactivate: () => void;
}) {
  const industryTypeLabel = item.industry_type && item.industry_type !== "unknown"
    ? t(`options.industry.${item.industry_type}`)
    : t("rulesPage.industryAny");
  const lifecycleAction = item.status === "archived" ? onReactivate : onArchive;
  const lifecycleLabel =
    item.status === "archived" ? t("rulesPage.reactivate") : t("rulesPage.archive");

  return (
    <div className="grid gap-4 py-4 md:grid-cols-[1.8fr_120px_220px_160px_150px] md:items-start">
      <div className="grid gap-1.5">
        <p className="text-sm font-extrabold text-[color:var(--ink)]">{item.name}</p>
        <p className="text-sm font-medium text-[color:var(--muted)]">{item.description}</p>
        <p className="text-xs font-bold uppercase tracking-[0.14em] text-[color:var(--muted)]">
          {item.counterparty_normalized}
        </p>
      </div>

      <div className="grid gap-1.5">
        <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)] md:hidden">
          {t("rulesPage.targetPcg")}
        </span>
        <span className="text-sm font-extrabold text-[color:var(--ink)]">{item.pcg_code}</span>
      </div>

      <div className="grid gap-2">
        <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)] md:hidden">
          {t("rulesPage.scopeAndStatus")}
        </span>
        <span className="text-sm font-medium text-[color:var(--muted)]">{industryTypeLabel}</span>
        <StatusPill status={item.status} t={t} />
      </div>

      <div className="grid gap-1.5">
        <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)] md:hidden">
          {t("rulesPage.updatedAt")}
        </span>
        <span className="text-sm font-medium text-[color:var(--muted)]">
          {formatRuleTimestamp(item.updated_at, locale)}
        </span>
      </div>

      <div className="flex flex-wrap gap-2 md:justify-end">
        <Button disabled={busy} onClick={onEdit} size="sm" type="button" variant="outline">
          {t("rulesPage.edit")}
        </Button>
        <Button disabled={busy} onClick={lifecycleAction} size="sm" type="button" variant="outline">
          {lifecycleLabel}
        </Button>
      </div>
    </div>
  );
}

function StatusPill({ status, t }: { status: string; t: (key: string) => string }) {
  const active = status !== "archived";

  return (
    <span
      className={cn(
        "inline-flex w-fit rounded-full border px-2.5 py-1 text-xs font-extrabold uppercase tracking-[0.14em]",
        active
          ? "border-emerald-200 bg-emerald-50 text-emerald-700"
          : "border-slate-200 bg-slate-100 text-slate-600",
      )}
    >
      {active ? t("rulesPage.statusActive") : t("rulesPage.statusArchived")}
    </span>
  );
}

function upsertRuleListItem(items: MemoryRuleListItem[], rule: MemoryRule) {
  const nextItem = toMemoryRuleListItem(rule);
  const remainingItems = items.filter((item) => item.slug !== nextItem.slug);

  return filterMemoryRules([...remainingItems, nextItem], {
    query: "",
    status: "all",
  });
}

function formatRuleTimestamp(value: string, locale: LocaleCode) {
  return new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

function getErrorMessage(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}
