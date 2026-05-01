"use client";

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Button, cn } from "@keeya/ui";
import { useTranslations } from "@/i18n/i18n-provider";

import { SettingsGlyph } from "@/components/workspace/settings-iconography";
import {
  SETTINGS_PAGE_DESCRIPTION_CLASS_NAME,
  SETTINGS_SECTION_META_CLASS_NAME,
  SETTINGS_SECTION_TITLE_CLASS_NAME,
} from "@/components/workspace/settings-theme";

type SettingsDrawerProps = {
  children: ReactNode;
  description: string;
  footer?: ReactNode;
  iconName?: Parameters<typeof SettingsGlyph>[0]["name"];
  iconToneClassName?: string;
  open: boolean;
  subtitle?: ReactNode;
  title: string;
  onClose: () => void;
};

export function SettingsDrawer({
  children,
  description,
  footer,
  iconName,
  iconToneClassName,
  open,
  subtitle,
  title,
  onClose,
}: SettingsDrawerProps) {
  const [mounted, setMounted] = useState(false);
  const titleId = useMemo(() => `settings-drawer-title-${title.toLowerCase().replace(/\s+/g, "-")}`, [title]);
  const t = useTranslations("common");

  useEffect(() => {
    setMounted(true);
  }, []);

  useEffect(() => {
    if (!open) {
      return;
    }

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onClose, open]);

  if (!mounted || !open) {
    return null;
  }

  return createPortal(
    <div className="fixed inset-0 z-[80]">
      <button
        aria-label={t("close")}
        className="absolute inset-0 bg-slate-950/35 backdrop-blur-[2px]"
        onClick={onClose}
        type="button"
      />
      <aside
        aria-labelledby={titleId}
        aria-modal="true"
        className={cn(
          "absolute right-0 top-0 flex h-full w-full max-w-[560px] flex-col border-l border-[color:var(--line)]",
          "bg-[color:var(--page)] shadow-[0_30px_80px_rgba(15,23,42,0.24)]",
        )}
        role="dialog"
      >
        <div className="flex items-start justify-between gap-4 border-b border-[color:var(--line)] px-5 py-5">
          <div className="space-y-3">
            {subtitle ? <div className={SETTINGS_SECTION_META_CLASS_NAME}>{subtitle}</div> : null}
            <div className="flex items-center gap-2">
              {iconName ? <SettingsGlyph className={iconToneClassName ?? "text-[color:var(--accent)]"} name={iconName} /> : null}
              <h3 className={SETTINGS_SECTION_TITLE_CLASS_NAME} id={titleId}>
                {title}
              </h3>
            </div>
            <p className={SETTINGS_PAGE_DESCRIPTION_CLASS_NAME + " max-w-lg"}>{description}</p>
          </div>
          <Button onClick={onClose} size="sm" type="button" variant="outline">
            {t("close")}
          </Button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5">{children}</div>

        {footer ? <div className="border-t border-[color:var(--line)] bg-white/90 px-5 py-4">{footer}</div> : null}
      </aside>
    </div>,
    document.body,
  );
}
