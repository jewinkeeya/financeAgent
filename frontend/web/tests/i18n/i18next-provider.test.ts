import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("i18n runtime provider", () => {
  it("uses react-i18next as the project i18n engine behind the local wrapper", () => {
    // 这个测试守住用户确认后的架构决策：业务代码仍使用项目内 `@/i18n`
    // 入口，但底层运行时必须交给 react-i18next，避免继续维护自研替代品。
    const packageJson = JSON.parse(readProjectFile("package.json")) as {
      dependencies?: Record<string, string>;
    };
    const providerSource = readProjectFile("src/i18n/i18n-provider.tsx");

    expect(packageJson.dependencies).toHaveProperty("i18next");
    expect(packageJson.dependencies).toHaveProperty("react-i18next");
    expect(providerSource).toContain("initReactI18next");
    expect(providerSource).toContain("I18nextProvider");
    expect(providerSource).toContain("useTranslation");
    expect(providerSource).toContain("useTranslations");
    expect(providerSource).not.toContain("\"zh-CN\"");
  });

  it("keeps the local translation function stable across unchanged renders", () => {
    // AI 编辑注释：Transactions 列表页会把 `useTranslations()` 的返回值放进 effect 依赖。
    // 这个 source guard 防止 wrapper 每次 render 都返回新函数，导致请求完成后的状态更新再次触发
    // Transactions 数据接口，把一次加载误放大成无限刷新。
    const providerSource = readProjectFile("src/i18n/i18n-provider.tsx");

    expect(providerSource).toContain("useCallback");
    expect(providerSource).toContain("return useCallback(");
    expect(providerSource).toContain("[i18n, namespace, t]");
    expect(providerSource).toContain("Transactions");
    expect(providerSource).not.toContain("/api/reports");
  });
});
