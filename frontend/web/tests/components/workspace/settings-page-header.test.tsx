import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { SettingsPageHeader } from "../../../src/components/workspace/settings-page-header";

describe("settings page header", () => {
  it("renders the shared workspace settings icon inside a centered frame", () => {
    const markup = renderToStaticMarkup(
      createElement(SettingsPageHeader, {
        description: "Manage your account and preferences",
        eyebrow: "Settings",
        title: "Settings",
      }),
    );

    expect(markup).toContain("place-items-center");
    expect(markup).toContain("text-[color:var(--ink)]");
    expect(markup).toContain("Manage your account and preferences");
    expect(markup).toContain("viewBox=\"0 0 24 24\"");
    expect(markup).toContain("M19 12a7 7 0 0 0-.1-1.2");
    // AI 编辑注释：所有 workspace 顶级页面标题都要稳定落在 26px，
    // Settings 作为共享设置壳的入口也不能再用移动端 24px、桌面 26px 的响应式尺寸。
    expect(markup).toContain("text-[26px] font-extrabold tracking-normal text-[color:var(--ink)]");
    expect(markup).not.toContain("text-2xl");
    expect(markup).not.toContain("sm:text-[26px]");
    expect(markup).not.toContain("clamp(2.1rem");
  });

  it("skips the eyebrow row when the current settings page already uses a self-descriptive title", () => {
    const markup = renderToStaticMarkup(
      createElement(SettingsPageHeader, {
        description: "Update company identity, language, and reporting defaults.",
        eyebrow: "",
        title: "Company settings",
      }),
    );

    // 中文注释：Company settings 这类页面标题已经完整表达层级，
    // 不应再额外渲染一行空的 SETTINGS eyebrow，否则会留下重复标题或空白占位。
    expect(markup).not.toContain("uppercase tracking-[0.18em]");
    expect(markup).toContain("Company settings");
  });
});
