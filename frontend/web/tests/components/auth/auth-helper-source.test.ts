import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("auth helper source contract", () => {
  it("routes activation and login components through auth-specific helper modules", () => {
    // 这组公开认证组件已经接入正式 auth 主链，
    // 因此源码里不应再残留 demo helper 命名，否则会继续误导后续维护者。
    const inviteSource = readProjectFile("src/components/auth/invite-code-form.tsx");
    const setupSource = readProjectFile("src/components/auth/company-setup-form.tsx");
    const loginSource = readProjectFile("src/components/auth/email-login-form.tsx");

    expect(inviteSource).toContain("auth-onboarding");
    expect(inviteSource).not.toContain("demo-onboarding");
    expect(setupSource).toContain("auth-onboarding");
    expect(setupSource).not.toContain("demo-onboarding");
    expect(loginSource).toContain("auth-onboarding");
    expect(loginSource).not.toContain("demo-onboarding");
  });

  it("routes the invite issue form through auth invitation helpers instead of demo invitation helpers", () => {
    const source = readProjectFile("src/components/demo/demo-invite-form.tsx");

    expect(source).toContain("auth-invitation");
    expect(source).not.toContain("demo-invitation");
  });
});
