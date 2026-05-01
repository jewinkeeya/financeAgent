"use client";

import { createElement, type InputHTMLAttributes, useEffect, useRef, useState } from "react";
import { Input, cn } from "@keeya/ui";

import { SettingsGlyph } from "@/components/workspace/settings-iconography";
import { useTranslations } from "@/i18n/i18n-provider";
import { buildSettingsDisplay } from "@/lib/settings-display";

type SettingsSecretInputProps = Omit<InputHTMLAttributes<HTMLInputElement>, "type"> & {
  revealDurationMs?: number;
};

export function SettingsSecretInput({
  className,
  disabled = false,
  revealDurationMs = 3000,
  value,
  ...props
}: SettingsSecretInputProps) {
  const t = useTranslations("settings");
  const copy = buildSettingsDisplay(t);
  const [visible, setVisible] = useState(false);
  const hideTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const hasValue = typeof value === "string" ? value.length > 0 : Boolean(value);

  useEffect(() => {
    return () => {
      clearHideTimer();
    };
  }, []);

  useEffect(() => {
    if (!hasValue || disabled) {
      clearHideTimer();
      setVisible(false);
    }
  }, [disabled, hasValue]);

  function clearHideTimer() {
    if (hideTimerRef.current === null) {
      return;
    }
    clearTimeout(hideTimerRef.current);
    hideTimerRef.current = null;
  }

  function handleToggleVisibility() {
    if (!hasValue || disabled) {
      return;
    }
    if (visible) {
      clearHideTimer();
      setVisible(false);
      return;
    }
    setVisible(true);
    clearHideTimer();
    // 管理员临时查看 secret 只允许非常短时间的明文暴露；
    // 这里把自动回掩码窗口收敛到 3 秒，既够用户快速核对输入，
    // 也能降低肩窥与长时间停留在明文态的风险。
    hideTimerRef.current = setTimeout(() => {
      setVisible(false);
      hideTimerRef.current = null;
    }, revealDurationMs);
  }

  return createElement(
    "div",
    { className: "relative" },
    createElement(Input, {
      ...props,
      className: cn("pr-12", className),
      disabled,
      type: visible ? "text" : "password",
      value,
    }),
    createElement(
      "button",
      {
        "aria-label": visible ? copy.teamIntegration.hideSecret : copy.teamIntegration.showSecret,
        className: cn(
          "absolute right-3 top-1/2 flex h-7 w-7 -translate-y-1/2 items-center justify-center rounded-full text-[color:var(--muted)] transition",
          "hover:bg-[color:var(--surface)] hover:text-[color:var(--accent)]",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color:var(--accent)]/25",
          "disabled:cursor-not-allowed disabled:opacity-40",
        ),
        disabled: disabled || !hasValue,
        onClick: handleToggleVisibility,
        title: visible ? copy.teamIntegration.hideSecret : copy.teamIntegration.showSecret,
        type: "button",
      },
      createElement(SettingsGlyph, {
        className: "text-current",
        name: visible ? "hideSecret" : "showSecret",
        size: 16,
      }),
    ),
  );
}
