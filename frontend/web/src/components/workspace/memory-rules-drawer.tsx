"use client";

import { INDUSTRY_TYPES } from "@keeya/contracts";
import { Button, Input } from "@keeya/ui";

import { SettingsDrawer } from "@/components/workspace/settings-drawer";
import type { MemoryRuleDraft } from "@/lib/memory-rules-form";

type MemoryRulesDrawerProps = {
  draft: MemoryRuleDraft | null;
  loading: boolean;
  mode: "create" | "edit";
  open: boolean;
  saveEnabled: boolean;
  saving: boolean;
  detailMeta?: {
    hitCount: number;
    status: string;
  } | null;
  t: (key: string) => string;
  onChange: (draft: MemoryRuleDraft) => void;
  onClose: () => void;
  onSave: () => void;
};

const FIELD_LABEL_CLASS_NAME = "text-sm font-bold text-[color:var(--ink)]";
const FIELD_HELPER_CLASS_NAME = "text-xs font-medium text-[color:var(--muted)]";
const NATIVE_FIELD_CLASS_NAME =
  "min-h-12 rounded-[8px] border border-[color:var(--line)] bg-white px-4 py-3 text-sm font-medium text-[color:var(--ink)] outline-none transition focus:border-[color:var(--accent)] focus:ring-2 focus:ring-[color:var(--accent)]/20";

export function MemoryRulesDrawer({
  draft,
  loading,
  mode,
  open,
  saveEnabled,
  saving,
  detailMeta,
  t,
  onChange,
  onClose,
  onSave,
}: MemoryRulesDrawerProps) {
  const title = mode === "create" ? t("rulesDrawer.createTitle") : t("rulesDrawer.editTitle");
  const saveLabel = mode === "create" ? t("rulesDrawer.saveCreate") : t("rulesDrawer.saveUpdate");
  const description =
    mode === "create"
      ? t("rulesDrawer.descriptionCreate")
      : t("rulesDrawer.descriptionEdit");

  return (
    <SettingsDrawer
      description={description}
      iconName="page"
      open={open}
      subtitle={t("rulesPage.title")}
      title={title}
      onClose={onClose}
      footer={
        <div className="flex items-center justify-end gap-3">
          <Button onClick={onClose} type="button" variant="outline">
            {t("common.cancel")}
          </Button>
          <Button disabled={saving || loading || !saveEnabled} onClick={onSave} type="button">
            {saving ? t("common.saving") : saveLabel}
          </Button>
        </div>
      }
    >
      {loading ? (
        <p className="text-sm font-bold text-[color:var(--muted)]">{t("rulesDrawer.loadingRule")}</p>
      ) : draft ? (
        <div className="grid gap-4">
          {detailMeta ? (
            <div className="grid gap-3 rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/45 p-4 sm:grid-cols-2">
              <MetadataRow label={t("rulesDrawer.currentStatus")} value={detailMeta.status} />
              <MetadataRow label={t("rulesDrawer.hitCount")} value={String(detailMeta.hitCount)} />
            </div>
          ) : null}

          <div className="grid gap-5 sm:grid-cols-2">
            <div className="grid gap-3">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="memory-rule-counterparty">
                {t("rulesDrawer.counterpartyName")}
              </label>
              <Input
                className="min-h-12 bg-white"
                id="memory-rule-counterparty"
                onChange={(event) =>
                  onChange({ ...draft, counterparty_name: event.target.value })
                }
                placeholder={t("rulesDrawer.counterpartyPlaceholder")}
                value={draft.counterparty_name}
              />
            </div>

            <div className="grid gap-3">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="memory-rule-pcg">
                {t("rulesDrawer.pcgCode")}
              </label>
              <Input
                className="min-h-12 bg-white"
                id="memory-rule-pcg"
                onChange={(event) => onChange({ ...draft, pcg_code: event.target.value })}
                placeholder={t("rulesDrawer.pcgCodePlaceholder")}
                value={draft.pcg_code}
              />
            </div>

            <div className="grid gap-3">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="memory-rule-industry">
                {t("rulesDrawer.industryType")}
              </label>
              <select
                className={NATIVE_FIELD_CLASS_NAME}
                id="memory-rule-industry"
                onChange={(event) => onChange({ ...draft, industry_type: event.target.value })}
                value={draft.industry_type}
              >
                <option value="">{t("rulesDrawer.industryTypePlaceholder")}</option>
                {INDUSTRY_TYPES.map((industryType) => (
                  <option key={industryType} value={industryType}>
                    {t(`options.industry.${industryType}`)}
                  </option>
                ))}
              </select>
            </div>

            <div className="grid gap-3">
              <label className={FIELD_LABEL_CLASS_NAME} htmlFor="memory-rule-confidence">
                {t("rulesDrawer.confidence")}
              </label>
              <Input
                className="min-h-12 bg-white"
                id="memory-rule-confidence"
                inputMode="decimal"
                onChange={(event) => onChange({ ...draft, confidence: event.target.value })}
                placeholder="1"
                value={draft.confidence}
              />
              <p className={FIELD_HELPER_CLASS_NAME}>{t("rulesDrawer.confidenceHint")}</p>
            </div>
          </div>

          <div className="grid gap-3">
            <label className={FIELD_LABEL_CLASS_NAME} htmlFor="memory-rule-reasoning">
              {t("rulesDrawer.reasoning")}
            </label>
            <textarea
              className={NATIVE_FIELD_CLASS_NAME + " min-h-[148px] resize-y"}
              id="memory-rule-reasoning"
              onChange={(event) => onChange({ ...draft, reasoning: event.target.value })}
              placeholder={t("rulesDrawer.reasoningPlaceholder")}
              value={draft.reasoning}
            />
          </div>

          <div className="rounded-[8px] border border-[color:var(--line)] bg-[color:var(--surface)]/45 p-4">
            {/* 中文注释：`apply_to_future` 是规则 topic 是否继续参与未来分类的关键开关。
                这里保持原生 checkbox 呈现，避免为了一个布尔字段额外扩展共享组件协议。 */}
            <label className="flex items-start gap-3" htmlFor="memory-rule-apply-future">
              <input
                checked={draft.apply_to_future}
                className="mt-1 h-4 w-4 rounded border-[color:var(--line)] text-[color:var(--accent)]"
                id="memory-rule-apply-future"
                onChange={(event) =>
                  onChange({ ...draft, apply_to_future: event.target.checked })
                }
                type="checkbox"
              />
              <span className="grid gap-1.5">
                <span className="text-sm font-bold text-[color:var(--ink)]">
                  {t("rulesDrawer.applyToFuture")}
                </span>
                <span className={FIELD_HELPER_CLASS_NAME}>{t("rulesDrawer.applyToFutureHint")}</span>
              </span>
            </label>
          </div>
        </div>
      ) : null}
    </SettingsDrawer>
  );
}

function MetadataRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="grid gap-1.5">
      <span className="text-xs font-extrabold uppercase tracking-[0.18em] text-[color:var(--muted)]">
        {label}
      </span>
      <span className="text-sm font-bold text-[color:var(--ink)]">{value}</span>
    </div>
  );
}
