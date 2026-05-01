import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("settings route source contract", () => {
  it("keeps app settings routes limited to the current first-class pages", () => {
    const routerSource = readProjectFile("src/router/app-router.tsx");
    const scaffoldSource = readProjectFile("src/lib/scaffold-routes.ts");
    const routerSettingsPaths = Array.from(
      routerSource.matchAll(/path="(settings\/[^"]+)"/g),
      ([, path]) => path,
    );
    const scaffoldSettingsPaths = Array.from(
      scaffoldSource.matchAll(/path: "(\/app\/settings\/[^"]+)"/g),
      ([, path]) => path,
    );

    // 中文注释：设置区只保留真实的一线页面清单。
    // 这个断言用“当前清单等值”守护路由，不再把已移除页面写成测试样例。
    expect(routerSettingsPaths).toEqual([
      "settings/accounting-profile",
      "settings/bank-accounts",
      "settings/company",
      "settings/pcg",
      "settings/rules",
    ]);
    expect(scaffoldSettingsPaths).toEqual([
      "/app/settings/accounting-profile",
      "/app/settings/bank-accounts",
      "/app/settings/company",
      "/app/settings/rules",
    ]);
  });

  it("registers the bank account settings page in app-router and scaffold-routes", () => {
    const routerSource = readProjectFile("src/router/app-router.tsx");
    const scaffoldSource = readProjectFile("src/lib/scaffold-routes.ts");

    expect(routerSource).toContain('path="settings/bank-accounts"');
    expect(scaffoldSource).toContain('path: "/app/settings/bank-accounts"');
    expect(scaffoldSource).toContain('copyKey: "bankAccounts"');
  });

  it("registers the rules management settings page in app-router and scaffold-routes", () => {
    const routerSource = readProjectFile("src/router/app-router.tsx");
    const scaffoldSource = readProjectFile("src/lib/scaffold-routes.ts");

    expect(routerSource).toContain('path="settings/rules"');
    expect(scaffoldSource).toContain('path: "/app/settings/rules"');
    expect(scaffoldSource).toContain('copyKey: "rulesManagement"');
  });
});
