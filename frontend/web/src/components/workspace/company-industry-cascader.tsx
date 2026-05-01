"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { cn } from "@keeya/ui";
import { useTranslations } from "@/i18n/i18n-provider";

import { SettingsGlyph } from "@/components/workspace/settings-iconography";
import { SETTINGS_SECTION_META_CLASS_NAME } from "@/components/workspace/settings-theme";
import { type LocaleCode } from "@/lib/company-profile-types";
import { getIndustryChildren, getIndustryTree, resolveIndustrySelection } from "@/lib/company-taxonomy";

type CompanyIndustryCascaderProps = {
  disabled?: boolean;
  locale: LocaleCode;
  value: string;
  onChange: (nextCode: string) => void;
};

export function CompanyIndustryCascader({ disabled = false, locale, value, onChange }: CompanyIndustryCascaderProps) {
  const t = useTranslations("settings");
  const rootRef = useRef<HTMLDivElement>(null);
  const selection = useMemo(() => resolveIndustrySelection(value, locale), [locale, value]);
  const [open, setOpen] = useState(false);
  const [activeTopCode, setActiveTopCode] = useState(selection.pathCodes[0] ?? "");
  const [activeSecondCode, setActiveSecondCode] = useState(selection.pathCodes[1] ?? "");

  const topOptions = useMemo(() => getIndustryTree(locale), [locale]);
  const secondOptions = useMemo(
    () => (activeTopCode ? getIndustryChildren(activeTopCode, locale) : []),
    [activeTopCode, locale],
  );
  const leafOptions = useMemo(
    () => (activeSecondCode ? getIndustryChildren(activeSecondCode, locale) : []),
    [activeSecondCode, locale],
  );
  const committedLeafCode = selection.pathCodes[2] ?? selection.normalizedCode;
  const selectedLeafCode = useMemo(
    () => (leafOptions.some((option) => option.code === committedLeafCode) ? committedLeafCode : ""),
    [committedLeafCode, leafOptions],
  );

  const displayLabel = selection.pathLabels.join(" / ");
  const hasValue = Boolean(displayLabel);
  const selectionPathKey = selection.pathCodes.join("|");

  useEffect(() => {
    if (open) {
      return;
    }

    setActiveTopCode(selection.pathCodes[0] ?? "");
    setActiveSecondCode(selection.pathCodes[1] ?? "");
  }, [open, selection.normalizedCode, selectionPathKey]);

  useEffect(() => {
    if (!open) {
      return;
    }

    function handleDocumentPointerDown(event: MouseEvent) {
      const target = event.target as Node | null;
      if (!target || !rootRef.current || rootRef.current.contains(target)) {
        return;
      }

      setOpen(false);
    }

    function handleDocumentKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setOpen(false);
      }
    }

    document.addEventListener("mousedown", handleDocumentPointerDown);
    document.addEventListener("keydown", handleDocumentKeyDown);

    return () => {
      document.removeEventListener("mousedown", handleDocumentPointerDown);
      document.removeEventListener("keydown", handleDocumentKeyDown);
    };
  }, [open]);

  function openDropdown() {
    if (!disabled) {
      setOpen(true);
    }
  }

  function handleTopSelect(nextTopCode: string) {
    setActiveTopCode(nextTopCode);
    const nextSecondOptions = getIndustryChildren(nextTopCode, locale);
    setActiveSecondCode(nextSecondOptions[0]?.code ?? "");

    if (!nextSecondOptions.length) {
      onChange(nextTopCode);
      setOpen(false);
    }
  }

  function handleSecondSelect(nextSecondCode: string) {
    setActiveSecondCode(nextSecondCode);
    const nextLeafOptions = getIndustryChildren(nextSecondCode, locale);

    if (!nextLeafOptions.length) {
      onChange(nextSecondCode);
      setOpen(false);
    }
  }

  function handleLeafSelect(nextLeafCode: string) {
    onChange(nextLeafCode);
    setOpen(false);
  }

  return (
    <div ref={rootRef} className="relative min-w-0">
      <button
        aria-expanded={open}
        aria-haspopup="dialog"
        className={triggerClassName(open, disabled, hasValue)}
        disabled={disabled}
        title={displayLabel || t("companyDrawer.chooseIndustryPath")}
        type="button"
        onClick={() => (open ? setOpen(false) : openDropdown())}
      >
        <span
          className={cn(
            "min-w-0 flex-1 truncate",
            hasValue ? "text-[color:var(--ink)]" : "text-[color:var(--muted)]",
          )}
        >
          {displayLabel || t("companyDrawer.chooseIndustryPath")}
        </span>
        <SettingsGlyph
          className={cn(
            "transition-transform",
            open ? "rotate-180 text-[color:var(--accent)]" : "text-[color:var(--muted)]",
          )}
          name="chevronDown"
          size={18}
        />
      </button>

      {open ? (
        <div className="absolute left-0 right-0 top-full z-30 mt-3 min-w-0 overflow-hidden rounded-[8px] border border-[color:var(--line)] bg-white shadow-[0_24px_48px_rgba(26,35,60,0.12)]">
          <div className="border-b border-[color:var(--line)] px-4 py-3">
            <p className={SETTINGS_SECTION_META_CLASS_NAME}>{t("companyDrawer.selectedPath")}</p>
            <p
              className="mt-1 block min-w-0 truncate text-sm font-semibold text-[color:var(--ink)]"
              title={displayLabel || t("companyDrawer.chooseIndustryPath")}
            >
              {displayLabel || t("companyDrawer.chooseIndustryPath")}
            </p>
          </div>
          <div className="grid min-w-0 md:grid-cols-3">
            <IndustryColumn
              activeCode={activeTopCode}
              emptyLabel={t("companyDrawer.selectIndustryCategory")}
              items={topOptions}
              title={t("companyDrawer.industryCategory")}
              onSelect={handleTopSelect}
            />
            <IndustryColumn
              activeCode={activeSecondCode}
              emptyLabel={t("companyDrawer.selectIndustryDivision")}
              items={secondOptions}
              title={t("companyDrawer.industryDivision")}
              onSelect={handleSecondSelect}
            />
            <IndustryColumn
              activeCode={selectedLeafCode}
              emptyLabel={t("companyDrawer.selectIndustryClass")}
              items={leafOptions}
              title={t("companyDrawer.industryClass")}
              onSelect={handleLeafSelect}
              last
            />
          </div>
        </div>
      ) : null}
    </div>
  );
}

type IndustryColumnProps = {
  activeCode: string;
  emptyLabel: string;
  items: Array<{ code: string; label: string }>;
  last?: boolean;
  title: string;
  onSelect: (code: string) => void;
};

function IndustryColumn({ activeCode, emptyLabel, items, last = false, title, onSelect }: IndustryColumnProps) {
  return (
    <section className={cn("min-h-64 min-w-0 border-[color:var(--line)] p-4", last ? "" : "md:border-r")}>
      <div className="mb-3 flex items-center justify-between gap-3">
        <p className={SETTINGS_SECTION_META_CLASS_NAME}>{title}</p>
        <span className="text-[11px] font-semibold text-[color:var(--muted)]">{items.length || 0}</span>
      </div>

      <div className="grid min-w-0 gap-1">
        {items.length ? (
          items.map((item) => {
            const selected = item.code === activeCode;

            return (
              <button
              className={cn(
                  "flex min-h-11 w-full min-w-0 items-center justify-between gap-3 rounded-[8px] px-3 py-2 text-left text-sm font-semibold transition",
                  selected
                    ? "bg-[color:var(--surface)] text-[color:var(--accent)]"
                    : "text-[color:var(--ink)] hover:bg-[color:var(--surface)]/70",
                )}
                key={item.code}
                title={item.label}
                type="button"
                onClick={() => onSelect(item.code)}
              >
                <span className="min-w-0 flex-1 truncate">{item.label}</span>
                {selected ? (
                  <SettingsGlyph className="text-[color:var(--accent)]" name="selectedLanguage" size={18} />
                ) : (
                  <SettingsGlyph className="text-[color:var(--muted)]" name="chevronRight" size={18} />
                )}
              </button>
            );
          })
        ) : (
          <div className="rounded-[8px] bg-[color:var(--surface)]/60 px-3 py-4 text-sm font-medium text-[color:var(--muted)]">
            {emptyLabel}
          </div>
        )}
      </div>
    </section>
  );
}

function triggerClassName(open: boolean, disabled: boolean, hasValue: boolean) {
  return cn(
    "flex min-h-12 w-full min-w-0 items-center justify-between gap-3 rounded-[8px] border bg-white px-4 py-3 text-left text-sm font-semibold outline-none transition",
    open
      ? "border-[color:var(--accent)] shadow-[0_0_0_2px_rgba(83,97,242,0.15)]"
      : "border-[color:var(--line)] hover:border-[color:var(--accent)] hover:bg-[color:var(--surface)]/40",
    hasValue ? "text-[color:var(--ink)]" : "text-[color:var(--muted)]",
    disabled && "cursor-not-allowed bg-[#f8fafc] text-[color:var(--muted)] hover:border-[color:var(--line)] hover:bg-[#f8fafc]",
  );
}
