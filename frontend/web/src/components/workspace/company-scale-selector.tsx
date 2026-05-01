"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { cn } from "@keeya/ui";
import { useTranslations } from "@/i18n/i18n-provider";

import { SettingsGlyph } from "@/components/workspace/settings-iconography";
import { type CompanyScaleCode, type LocaleCode } from "@/lib/company-profile-types";
import { getCompanyScaleLabel, getCompanyScaleOptions } from "@/lib/company-taxonomy";

type CompanyScaleSelectorProps = {
  disabled?: boolean;
  locale: LocaleCode;
  value: CompanyScaleCode | "";
  onChange: (nextCode: CompanyScaleCode) => void;
};

export function CompanyScaleSelector({ disabled = false, locale, value, onChange }: CompanyScaleSelectorProps) {
  const rootRef = useRef<HTMLDivElement>(null);
  const t = useTranslations("settings");
  const options = useMemo(() => getCompanyScaleOptions(locale), [locale]);
  const [open, setOpen] = useState(false);

  const displayLabel = value ? getCompanyScaleLabel(value, locale) : "";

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

  return (
    <div ref={rootRef} className="relative min-w-0">
      <button
        aria-expanded={open}
        aria-haspopup="dialog"
        className={triggerClassName(open, disabled, Boolean(displayLabel))}
        disabled={disabled}
        title={displayLabel || t("companyDrawer.selectCompanySize")}
        type="button"
        onClick={() => (open ? setOpen(false) : setOpen(true))}
      >
        <span
          className={cn(
            "min-w-0 flex-1 truncate",
            displayLabel ? "text-[color:var(--ink)]" : "text-[color:var(--muted)]",
          )}
        >
          {displayLabel || t("companyDrawer.selectCompanySize")}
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
        <div className="absolute left-0 right-0 top-full z-30 mt-3 overflow-hidden rounded-[8px] border border-[color:var(--line)] bg-white shadow-[0_24px_48px_rgba(26,35,60,0.12)]">
          <div className="grid gap-1 p-3">
            {options.map((option) => {
              const selected = option.code === value;

              return (
                <button
                  className={cn(
                    "flex min-h-12 items-center justify-between gap-3 rounded-[8px] px-3 py-2 text-left text-sm font-semibold transition",
                    selected
                      ? "bg-[color:var(--surface)] text-[color:var(--accent)]"
                      : "text-[color:var(--ink)] hover:bg-[color:var(--surface)]/70",
                  )}
                  key={option.code}
                  type="button"
                  onClick={() => {
                    onChange(option.code);
                    setOpen(false);
                  }}
                >
                  <span>{option.label}</span>
                  {selected ? (
                    <SettingsGlyph className="text-[color:var(--accent)]" name="selectedLanguage" size={18} />
                  ) : (
                    <span className="h-[18px] w-[18px]" />
                  )}
                </button>
              );
            })}
          </div>
        </div>
      ) : null}
    </div>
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
