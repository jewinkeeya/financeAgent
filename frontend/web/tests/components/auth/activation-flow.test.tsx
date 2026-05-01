import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("activation flow", () => {
  it("keeps invite resolution and company setup in one page state machine", () => {
    const source = readProjectFile("src/components/auth/activation-flow.tsx");

    expect(source).toContain("code_entry");
    expect(source).toContain("resolving");
    expect(source).toContain("company_setup");
    expect(source).toContain("invalid");
    expect(source).toContain("InviteCodeForm");
    expect(source).toContain("CompanySetupForm");
  });

  it("passes the resolved locator directly into company setup submission", () => {
    const source = readProjectFile("src/components/auth/company-setup-form.tsx");

    expect(source).toContain("activationLocator");
    expect(source).toContain("companyScaleCode");
    expect(source).toContain("mainBusinessCode");
    expect(source).toContain("defaultLocale");
    expect(source).not.toContain("sessionStorage");
  });

  it("keeps activate as the only route that owns company setup", () => {
    const routerSource = readProjectFile("src/router/app-router.tsx");
    const scaffoldSource = readProjectFile("src/lib/scaffold-routes.ts");

    // Company setup 是 activation flow 的后续状态，不再允许单独注册页面路径；
    // 这样 Magic Link 进入后只解析一次邀请码，再直接切换到 setup form。
    expect(routerSource).toContain('path="/activate"');
    expect(routerSource).not.toContain("/setup/company");
    expect(scaffoldSource).not.toContain("/setup/company");
  });

  it("guards query locator auto resolution against strict effect replay", () => {
    const source = readProjectFile("src/components/auth/invite-code-form.tsx");

    // 当前测试环境没有 DOM renderer，这里用源码契约守护用户可见的不变量：
    // /activate?token=... 或 /activate?invite_code=... 首次进入时只能 resolve 一次；
    // React StrictMode 会重放 effect，组件必须用跨 render 的 ref 记住已经自动提交过的 locator。
    expect(source).toContain("lastAutoResolvedLocatorKeyRef");
    expect(source).toContain("createActivationLocatorKey");
    expect(source).toContain("lastAutoResolvedLocatorKeyRef.current === locatorKey");
  });
});
