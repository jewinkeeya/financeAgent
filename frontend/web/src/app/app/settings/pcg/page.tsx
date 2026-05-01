"use client";

import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Badge, Button, Input } from "@keeya/ui";

import { PcgSettingsDrawer } from "@/components/workspace/pcg-settings-drawer";
import { SettingsPageHeader } from "@/components/workspace/settings-page-header";
import {
  SETTINGS_PANEL_CLASS_NAME,
  SETTINGS_SECTION_TITLE_CLASS_NAME,
} from "@/components/workspace/settings-theme";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import type { LocaleCode } from "@/i18n/locales";
import {
  createPcgCategory,
  fetchPcgSettingsCatalog,
  updatePcgCategory,
  type PcgSettingsCatalogResponse,
  type PcgSettingsItem,
} from "@/lib/pcg-settings-api";
import {
  buildCreatePayload,
  buildUpdatePayload,
  countPcgStatus,
  createEmptyPcgCategoryDraft,
  createPcgCategoryDraft,
  filterPcgCategories,
  formatPcgTimestamp,
  isPcgDraftSubmittable,
  type PcgCategoryDraft,
  type PcgStatusFilter,
} from "@/lib/pcg-settings-form";

const PAGE_SHELL_CLASS_NAME = "mx-auto flex w-full max-w-[1200px] flex-col gap-4 pb-4 pt-4";

export default function PcgSettingsPage() {
  const navigate = useNavigate();
  const locale = useLocale() as LocaleCode;
  const t = useTranslations("settings");
  const loadSettingsErrorLabel = t("errors.loadSettings");

  const [catalog, setCatalog] = useState<PcgSettingsCatalogResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<PcgStatusFilter>("all");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerMode, setDrawerMode] = useState<"create" | "edit">("create");
  const [draft, setDraft] = useState<PcgCategoryDraft | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let active = true;

    async function loadCatalog() {
      setIsLoading(true);

      try {
        // 维护页进入后直接拉全量主数据，前端本地再做搜索/状态筛选，
        // 这样新增或编辑成功后可以立即复用同一份内存快照更新列表。
        const nextCatalog = await fetchPcgSettingsCatalog();

        if (!active) {
          return;
        }

        setCatalog(nextCatalog);
        setError(null);
      } catch (loadError) {
        if (!active) {
          return;
        }

        setError(getErrorMessage(loadError, loadSettingsErrorLabel));
      } finally {
        if (active) {
          setIsLoading(false);
        }
      }
    }

    void loadCatalog();

    return () => {
      active = false;
    };
  }, [loadSettingsErrorLabel]);

  const filteredItems = useMemo(
    () =>
      filterPcgCategories(catalog?.items ?? [], {
        query,
        status: statusFilter,
      }),
    [catalog?.items, query, statusFilter],
  );
  const summary = useMemo(() => countPcgStatus(catalog?.items ?? []), [catalog?.items]);
  const saveEnabled = draft ? isPcgDraftSubmittable(draft, drawerMode) : false;

  function openCreateDrawer() {
    setDrawerMode("create");
    setDraft(createEmptyPcgCategoryDraft());
    setDrawerOpen(true);
  }

  function openEditDrawer(item: PcgSettingsItem) {
    setDrawerMode("edit");
    setDraft(createPcgCategoryDraft(item));
    setDrawerOpen(true);
  }

  function closeDrawer() {
    setDrawerOpen(false);
    setDraft(null);
  }

  async function handleSave() {
    if (!draft) {
      return;
    }

    setSaving(true);

    try {
      const response =
        drawerMode === "create"
          ? await createPcgCategory(buildCreatePayload(draft))
          : await updatePcgCategory(draft.pcg_code, buildUpdatePayload(draft));

      setCatalog((currentCatalog) => {
        // 这里不强制重新整页刷新，而是把服务端回写的单条记录合回本地列表。
        // 这样能保留用户当前搜索词、筛选条件和滚动位置，维护操作体验更稳定。
        const currentItems = currentCatalog?.items ?? [];
        const remainingItems = currentItems.filter((item) => item.pcg_code !== response.item.pcg_code);
        const nextItems = sortPcgItems([...remainingItems, response.item]);

        return {
          items: nextItems,
          total: nextItems.length,
        };
      });
      setError(null);
      closeDrawer();
    } catch (saveError) {
      setError(getErrorMessage(saveError, t("errors.saveCompany")));
    } finally {
      setSaving(false);
    }
  }

  if (isLoading && !catalog) {
    return (
      <div className={PAGE_SHELL_CLASS_NAME}>
        <SettingsPageHeader
          description={t("pcgPage.description")}
          eyebrow={t("page.title")}
          title={t("pcgPage.title")}
        />
        <section className={SETTINGS_PANEL_CLASS_NAME}>
          <p className="text-sm font-bold text-[color:var(--muted)]">{t("common.loading")}</p>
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
              {t("pcgPage.backToCompany")}
            </Button>
            <Button onClick={openCreateDrawer} type="button">
              {t("pcgPage.createCategory")}
            </Button>
          </div>
        }
        description={t("pcgPage.description")}
        eyebrow={t("page.title")}
        title={t("pcgPage.title")}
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
        <div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
          <div className="grid gap-2">
            <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{t("pcgPage.entryTitle")}</h2>
            <p className="max-w-3xl text-sm font-medium leading-6 text-[color:var(--muted)]">
              {t("pcgPage.entryDescription")}
            </p>
          </div>

          <div className="grid w-full gap-3 sm:max-w-[420px]">
            <label className="text-sm font-bold text-[color:var(--ink)]" htmlFor="pcg-search">
              {t("pcgPage.searchLabel")}
            </label>
            <Input
              className="min-h-12 bg-white"
              id="pcg-search"
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t("pcgPage.searchPlaceholder")}
              value={query}
            />
          </div>
        </div>

        <div className="mt-4 grid gap-3 sm:grid-cols-3">
          <SummaryCard label={t("pcgPage.totalCategories")} value={summary.total} />
          <SummaryCard label={t("pcgPage.activeCategories")} value={summary.active} />
          <SummaryCard label={t("pcgPage.inactiveCategories")} value={summary.inactive} />
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-3">
          <FilterChip
            active={statusFilter === "all"}
            label={t("pcgPage.statusAll")}
            onClick={() => setStatusFilter("all")}
          />
          <FilterChip
            active={statusFilter === "active"}
            label={t("pcgPage.statusActive")}
            onClick={() => setStatusFilter("active")}
          />
          <FilterChip
            active={statusFilter === "inactive"}
            label={t("pcgPage.statusInactive")}
            onClick={() => setStatusFilter("inactive")}
          />
        </div>
      </section>

      <section className={SETTINGS_PANEL_CLASS_NAME}>
        <div className="grid gap-3 border-b border-[color:var(--line)] pb-4 md:grid-cols-[140px_1.5fr_1fr_180px_96px]">
          <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
            {t("pcgPage.codeAndClass")}
          </span>
          <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
            {t("pcgPage.labels")}
          </span>
          <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
            {t("pcgPage.scopeAndBucket")}
          </span>
          <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
            {t("pcgPage.updatedAt")}
          </span>
          <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
            {t("pcgPage.actions")}
          </span>
        </div>

        {filteredItems.length ? (
          <div className="divide-y divide-[color:var(--line)]">
            {filteredItems.map((item) => (
              <div className="grid gap-4 py-5 md:grid-cols-[140px_1.5fr_1fr_180px_96px]" key={item.pcg_code}>
                <div className="grid gap-2">
                  <p className="text-lg font-extrabold text-[color:var(--ink)]">{item.pcg_code}</p>
                  <Badge variant="default">
                    {t("pcgPage.classPrefix")} {item.pcg_class}
                  </Badge>
                </div>

                <div className="grid gap-1">
                  <p className="text-sm font-extrabold text-[color:var(--ink)]">{item.display_name_sme}</p>
                  <p className="text-sm font-medium text-[color:var(--muted)]">{item.label_fr}</p>
                  {item.label_en ? (
                    <p className="text-xs font-medium text-[color:var(--muted)]">{item.label_en}</p>
                  ) : null}
                </div>

                <div className="grid gap-2">
                  <p className="text-sm font-medium text-[color:var(--muted)]">
                    {item.industry_scope.join(", ")}
                  </p>
                  {item.report_bucket ? (
                    <p className="text-xs font-semibold text-[color:var(--ink)]">{item.report_bucket}</p>
                  ) : null}
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant={item.is_active ? "success" : "warning"}>
                      {item.is_active ? t("pcgPage.statusEnabled") : t("pcgPage.statusDisabled")}
                    </Badge>
                    <Badge variant={item.needs_invoice ? "default" : "warning"}>
                      {item.needs_invoice ? t("pcgPage.needsInvoiceYes") : t("pcgPage.needsInvoiceNo")}
                    </Badge>
                  </div>
                </div>

                <div className="grid gap-1">
                  <p className="text-sm font-medium text-[color:var(--ink)]">
                    {formatPcgTimestamp(item.updated_at, locale) ?? t("common.never")}
                  </p>
                  <p className="text-xs font-medium text-[color:var(--muted)]">{item.chart_version}</p>
                </div>

                <div className="flex items-start justify-start md:justify-end">
                  <Button onClick={() => openEditDrawer(item)} size="sm" type="button" variant="outline">
                    {t("pcgPage.edit")}
                  </Button>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div className="grid gap-2 py-4">
            <p className="text-base font-extrabold text-[color:var(--ink)]">{t("pcgPage.emptyTitle")}</p>
            <p className="text-sm font-medium leading-6 text-[color:var(--muted)]">
              {t("pcgPage.emptyDescription")}
            </p>
          </div>
        )}
      </section>

      <PcgSettingsDrawer
        draft={draft}
        mode={drawerMode}
        open={drawerOpen}
        saveEnabled={saveEnabled}
        saving={saving}
        t={t}
        onChange={setDraft}
        onClose={closeDrawer}
        onSave={() => void handleSave()}
      />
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
  // 状态筛选只影响当前内存列表，不触发额外请求，避免“筛选一次打一请求”
  // 把简单的管理页交互复杂化。
  // AI 编辑注释：筛选项是语义 pill，而不是矩形工作区容器；
  // 因此这里显式使用 rounded-full，避免被全站 8px 矩形圆角护栏误判为大圆角卡片。
  return (
    <button
      className={
        active
          ? "rounded-full border border-[color:var(--accent)] bg-[color:var(--surface)] px-4 py-2 text-sm font-extrabold text-[color:var(--accent)]"
          : "rounded-full border border-[color:var(--line)] bg-white px-4 py-2 text-sm font-extrabold text-[color:var(--ink)] transition hover:border-[color:var(--accent)] hover:bg-[color:var(--surface)]"
      }
      onClick={onClick}
      type="button"
    >
      {label}
    </button>
  );
}

function SummaryCard({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/50 p-4">
      <p className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">{label}</p>
      <p className="mt-3 text-2xl font-extrabold text-[color:var(--ink)]">{value}</p>
    </div>
  );
}

function getErrorMessage(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}

function sortPcgItems(items: PcgSettingsItem[]) {
  // 维护页固定按“科目大类 -> 科目编码”排序，确保新增/编辑后列表位置稳定，
  // 也方便和财务主数据文档里的顺序对照排查。
  return items.slice().sort((left, right) => {
    if (left.pcg_class !== right.pcg_class) {
      return left.pcg_class - right.pcg_class;
    }
    return left.pcg_code.localeCompare(right.pcg_code);
  });
}
