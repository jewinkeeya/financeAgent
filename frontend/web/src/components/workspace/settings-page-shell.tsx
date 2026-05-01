"use client";

import { createElement, type ButtonHTMLAttributes, type ReactNode } from "react";
import { Button, cn } from "@keeya/ui";

import { SettingsGlyph } from "@/components/workspace/settings-iconography";
import { SettingsPageHeader } from "@/components/workspace/settings-page-header";
import {
  SETTINGS_PAGE_SHELL_CLASS_NAME,
  SETTINGS_STATUS_DANGER_PANEL_CLASS_NAME,
  SETTINGS_STATUS_NEUTRAL_PANEL_CLASS_NAME,
} from "@/components/workspace/settings-theme";

type SettingsPageShellProps = {
  action?: ReactNode;
  children: ReactNode;
  description: string;
  eyebrow?: string;
  footer?: ReactNode;
  title: string;
};

type SettingsStatusPanelProps = {
  actionLabel?: string;
  className?: string;
  message: string;
  onAction?: () => void;
  tone?: "danger" | "neutral";
};

type SettingsSectionActionProps = Omit<ButtonHTMLAttributes<HTMLButtonElement>, "children"> & {
  iconName: Parameters<typeof SettingsGlyph>[0]["name"];
  label: string;
};

export function SettingsPageShell({ action, children, description, eyebrow, footer, title }: SettingsPageShellProps) {
  return createElement(
    "div",
    { className: SETTINGS_PAGE_SHELL_CLASS_NAME },
    createElement(SettingsPageHeader, { action, description, eyebrow, title }),
    children,
    footer ?? null,
  );
}

export function SettingsStatusPanel({
  actionLabel,
  className,
  message,
  onAction,
  tone = "danger",
}: SettingsStatusPanelProps) {
  const panelClassName =
    tone === "danger" ? SETTINGS_STATUS_DANGER_PANEL_CLASS_NAME : SETTINGS_STATUS_NEUTRAL_PANEL_CLASS_NAME;
  const messageClassName =
    tone === "danger" ? "text-sm font-bold text-rose-700" : "text-sm font-bold text-[color:var(--muted)]";

  return createElement(
    "div",
    { className: cn(panelClassName, className) },
    createElement(
      "div",
      { className: "flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between" },
      createElement("p", { className: messageClassName }, message),
      actionLabel && onAction
        ? createElement(
            Button,
            {
              onClick: onAction,
              size: "sm",
              type: "button",
              variant: "outline",
            },
            actionLabel,
          )
        : null,
    ),
  );
}

export function SettingsSectionAction({
  className,
  iconName,
  label,
  type = "button",
  ...props
}: SettingsSectionActionProps) {
  return createElement(
    Button,
    {
      className: cn(
        "h-auto min-h-11 gap-1.5 px-2 text-[color:var(--muted)] hover:text-[color:var(--accent)]",
        className,
      ),
      size: "sm",
      type,
      variant: "ghost",
      ...props,
    },
    createElement(SettingsGlyph, { className: "text-current", name: iconName }),
    createElement("span", null, label),
  );
}
