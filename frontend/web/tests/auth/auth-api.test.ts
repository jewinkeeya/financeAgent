import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("auth api", () => {
  it("issues invitations for the activation page and accepts manual delivery fields", () => {
    const source = readProjectFile("src/auth/auth-api.ts");

    // 后端 issue 响应现在会返回真实 code/link，方便运营在邮件链路异常时人工转发；
    // 前端 client 仍只把发送状态暴露给 demo 表单，不把 locator 当作页面跳转依据。
    expect(source).toContain('"/auth/invitations/issue"');
    expect(source).toContain('nextPath: "/activate"');
    expect(source).toContain("magic_link_url");
    expect(source).toContain("invite_code");
    expect(source).toContain("delivery_status");
    expect(source).not.toContain('nextPath: "/setup/company"');
  });

  it("completes activation with an explicit locator and profile payload", () => {
    const source = readProjectFile("src/auth/auth-api.ts");

    expect(source).toContain("activationLocator");
    expect(source).toContain('main_business_code');
    expect(source).toContain('company_scale_code');
    expect(source).toContain('default_locale');
    expect(source).toContain('nextPath: "/app"');
    expect(source).not.toContain('nextPath: "/app/dashboard"');
    expect(source).not.toContain("readActivationLocator()");
  });

  it("supports login magic links from query parameters", () => {
    const source = readProjectFile("src/auth/auth-api.ts");

    expect(source).not.toContain("previewMagicLinkUrl");
    expect(source).toContain('input.challengeType === "magic_link"');
  });

  it("keeps auth adapters on auth-specific helpers instead of demo helper modules", () => {
    // PRD06 主链已经不再是 demo stub；
    // 这个测试守护 auth-api 适配层的命名和依赖边界，避免继续混用 demo helper。
    const source = readProjectFile("src/auth/auth-api.ts");

    expect(source).not.toContain("demo-onboarding");
    expect(source).not.toContain("demo-invitation");
  });

  it("keeps login challenge server timing metadata out of the frontend API", () => {
    const source = readProjectFile("src/auth/auth-api.ts");

    // 验证码有效期、发送次数和后端冷却窗口都是服务端状态；
    // auth API 不应该把这些字段映射给前端倒计时。
    expect(source).not.toContain("cooldown_seconds");
    expect(source).not.toContain("resend_available_at");
    expect(source).not.toContain("delivery_count");
    expect(source).not.toContain("cooldownSeconds");
    expect(source).not.toContain("resendAvailableAt");
    expect(source).not.toContain("deliveryCount");
  });
});
