import { createElement, type ReactNode } from "react";

import { cn } from "@keeya/ui";

import { WorkspaceSettingsIcon } from "@/components/workspace/workspace-settings-icon";
import {
  SETTINGS_ICON_FRAME_CLASS_NAME,
  SETTINGS_PAGE_DESCRIPTION_CLASS_NAME,
  SETTINGS_PAGE_TITLE_CLASS_NAME,
  SETTINGS_SECTION_META_CLASS_NAME,
} from "@/components/workspace/settings-theme";

type SettingsPageHeaderProps = {
  action?: ReactNode;
  description: string;
  eyebrow?: string;
  title: string;
};

export function SettingsPageHeader({ action, description, eyebrow, title }: SettingsPageHeaderProps) {
  return createElement(
    "header",
    { className: "flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between" },
    createElement(
      "div",
      { className: "flex items-center gap-4" },
      createElement(
        "div",
        { className: SETTINGS_ICON_FRAME_CLASS_NAME },
        createElement(WorkspaceSettingsIcon, { className: "h-7 w-7 text-[color:var(--accent)]" }),
      ),
      createElement(
        "div",
        { className: "space-y-2" },
        // 中文注释：部分设置页（例如 Company settings）主标题已经完整表达页面层级，
        // 这里仅在明确传入 eyebrow 时才渲染眉标题，避免出现重复标题或空白占位。
        eyebrow ? createElement("p", { className: SETTINGS_SECTION_META_CLASS_NAME }, eyebrow) : null,
        createElement(
          "div",
          { className: "space-y-1.5" },
          createElement("h1", { className: SETTINGS_PAGE_TITLE_CLASS_NAME }, title),
          createElement("p", { className: cn(SETTINGS_PAGE_DESCRIPTION_CLASS_NAME, "max-w-2xl") }, description),
        ),
      ),
    ),
    action ? createElement("div", { className: "flex shrink-0 items-center gap-3" }, action) : null,
  );
}
