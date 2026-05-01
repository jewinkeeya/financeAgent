import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { getMessagesForLocale } from "../../../../src/i18n/messages";
import { getNestedMessage } from "../../../../src/i18n/translator";

const projectRoot = fileURLToPath(new URL("../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("main chat page i18n", () => {
  it("uses an existing scaffold message namespace for the welcome message", () => {
    const source = readProjectFile("src/app/app/chat/page.tsx");
    const namespaceMatch = source.match(/useTranslations\("([^"]+)"\)/);

    // 中文注释：Main Chat 欢迎语直接展示在首屏对话流里；如果页面命名空间和消息目录脱节，
    // react-i18next 会把完整 key 原样渲染给用户，因此这里用源码契约守住页面读取的
    // namespace 必须能在所有 locale catalog 中解析到 `description`。
    expect(namespaceMatch?.[1]).toBeTruthy();

    for (const locale of ["en-US", "fr-FR"] as const) {
      const message = getNestedMessage(
        getMessagesForLocale(locale),
        `${namespaceMatch?.[1]}.description`,
      );

      expect(message).toEqual(expect.any(String));
      expect(message).not.toBe(`${namespaceMatch?.[1]}.description`);
    }
  });

  it("keeps default composer quick actions wired to localized copy", () => {
    const source = readProjectFile("src/app/app/chat/page.tsx");

    // 中文注释：Main Chat 输入框下方的 Reports / Analysis chips
    // 是产品入口，不是 CopilotKit 临时 suggestion；迁移 view model 时不能再把
    // `suggestions` 置空，否则首屏 composer 会丢掉这些稳定入口。
    expect(source).toContain('useTranslations("mainChat.quickActions")');
    expect(source).not.toContain("suggestions: []");
    expect(source).toContain('href: "/app/artifacts/reports"');
    expect(source).not.toContain('href: "/app/artifacts/forecast"');
    expect(source).toContain('label: tQuickActions("reports.label")');
    expect(source).not.toContain('label: tQuickActions("forecast.label")');
    expect(source).toContain('label: tQuickActions("analysis.label")');

    for (const locale of ["en-US", "fr-FR"] as const) {
      for (const actionKey of ["reports", "analysis"] as const) {
        expect(getNestedMessage(getMessagesForLocale(locale), `mainChat.quickActions.${actionKey}.label`))
          .toEqual(expect.any(String));
        expect(getNestedMessage(getMessagesForLocale(locale), `mainChat.quickActions.${actionKey}.message`))
          .toEqual(expect.any(String));
      }
    }
  });
});
