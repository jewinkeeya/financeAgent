import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

/**
 * This visual contract intentionally reads source because the current Vitest
 * setup uses a node environment and this JSX-heavy shell has no browser test
 * renderer yet.
 */
function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("auth onboarding shell", () => {
  it("keeps the auth card brand-led without rendering a separate logo mark", () => {
    // 认证页的白色卡片已经足够承载品牌与表单任务；单独的 K logo 会制造多余焦点，
    // 这里守住“只保留 Keeya 标题，不再渲染图形 logo”的新视觉约束。
    const source = readProjectFile("src/components/auth/keeya-onboarding-shell.tsx");

    expect(source).toContain('title = "Keeya"');
    expect(source).not.toContain("showLogo");
    expect(source).not.toContain("aria-label=\"Keeya\"");
    expect(source).not.toContain("role=\"img\"");
    expect(source).not.toContain("h-20 w-20");
    expect(source).not.toContain("text-[34px]");
    expect(source).not.toContain("h-28 w-28");
    expect(source).not.toContain("bg-gradient-to-br");
    expect(source).not.toContain("shadow-[0_24px_60px");
  });

  it("renders the public language switcher inside the onboarding card footer", () => {
    // 认证入口是未登录用户第一次建立产品信任的位置；语言选择仍必须公开可见，
    // 但它属于辅助设置，应该跟随白色认证卡片，而不是固定在页面右上角抢占主视觉。
    const source = readProjectFile("src/components/auth/keeya-onboarding-shell.tsx");
    const childrenIndex = source.indexOf("{children}");
    const languageSwitcherIndex = source.indexOf("<AuthLanguageSwitcher />");

    expect(source).toContain("AuthLanguageSwitcher");
    expect(source).toContain("setLocalePreference");
    expect(source).toContain("useLocale");
    expect(source).toContain("LOCALE_CODES");
    expect(source).toContain("auth.language.title");
    expect(source).toContain("aria-pressed={active}");
    expect(source).toContain("border-t border-[color:var(--line)]");
    expect(source).not.toContain("fixed left-1/2 top-5");
    expect(source).not.toContain("sm:right-5");
    expect(childrenIndex).toBeGreaterThan(-1);
    expect(languageSwitcherIndex).toBeGreaterThan(childrenIndex);
  });

  it("uses a globally recognizable globe icon for language selection", () => {
    // 语言切换表达的是界面语言设置，不是内容翻译；地球图标比“文/A”更适合
    // 国内外用户共同理解，也避免把该控件误读成翻译功能入口。
    const source = readProjectFile("src/components/auth/keeya-onboarding-shell.tsx");

    expect(source).toContain('aria-label={t("auth.language.title")}');
    expect(source).toContain('cx="12"');
    expect(source).toContain('cy="12"');
    expect(source).toContain('r="9"');
    expect(source).not.toContain("M4 5h10M9 3v2");
    expect(source).not.toContain("M14 21l4-10 4 10");
  });

  it("keeps company setup in the same branded auth shell", () => {
    const source = readProjectFile("src/components/auth/company-setup-form.tsx");

    expect(source).toContain("<KeeyaOnboardingShell");
    expect(source).not.toContain("showLogo");
  });
});

describe("email login form", () => {
  it("exposes a fixed email, verification-code, send-code, and login layout", () => {
    // 这是登录页的用户可见流程契约：本轮只允许邮箱验证码登录，并且验证码输入框
    // 要和发送验证码按钮固定出现在同一张表单里，避免再次回到分阶段出现输入框的交互。
    const source = readProjectFile("src/components/auth/email-login-form.tsx");

    expect(source).toContain("useTranslations(\"auth.login\")");
    expect(source).toContain("challengeType: \"email_code\"");
    expect(source).toContain("t(\"metaLabel\")");
    expect(source).toContain("t(\"verificationCode\")");
    expect(source).toContain("requestVerificationCode");
    expect(source).toContain("grid-cols-[minmax(0,1fr)_8.5rem]");
    expect(source).not.toContain("sm:grid-cols-[minmax(0,1fr)_8.5rem]");
    expect(source).toContain("t(\"sendCode\")");
    expect(source).toContain("t(\"loginButton\")");
    expect(source).not.toContain("{hasRequestedCode ? (");
    expect(source).not.toContain("LoginMode");
  });

  it("switches Send Code into a local UI countdown after accepted response", () => {
    const source = readProjectFile("src/components/auth/email-login-form.tsx");

    // 发送验证码后的倒计时只是本地 UX 锁，不能读取后端冷却时间或验证码有效期；
    // 后端节流在服务端独立执行，前端只在 accepted 后启动固定 UI countdown。
    expect(source).toContain("SEND_CODE_UI_COUNTDOWN_SECONDS");
    expect(source).toContain("sendCodeCountdownUntil");
    expect(source).toContain("cooldownRemainingSeconds");
    expect(source).toContain("setSendCodeCountdownUntil");
    expect(source).toContain("t(\"resendCountdown\"");
    expect(source).toContain("disabled={isSubmitting || isSendCodeCoolingDown}");
    expect(source).not.toContain("payload.resendAvailableAt");
    expect(source).not.toContain("payload.cooldownSeconds");
    expect(source).not.toContain("<StatusText kind=\"success\">{submitState.message}</StatusText>");
  });

  it("renders the login CTA with an inline gradient fallback instead of a purged background utility", () => {
    const source = readProjectFile("src/components/auth/email-login-form.tsx");

    // 登录主按钮之前使用了 `bg-[linear-gradient(...)]` 这类构建产物里未保留的 class，
    // 再叠加 twMerge 会把共享 Button 的渐变类并掉，最终变成白底白字的空按钮。
    // 这里守住“显式 style 渐变 + 不再依赖被清掉的 utility”这个回归修复契约。
    expect(source).toContain('style={{ background: "linear-gradient(90deg, var(--brand-start), var(--brand-end))" }}');
    expect(source).not.toContain('bg-[linear-gradient(90deg,var(--brand-start),var(--brand-end))]');
  });
});

describe("public invitation forms", () => {
  it("keeps the invite-code activation page aligned with the PRD P02 visual", () => {
    // 邀请码页是企业负责人首次激活的备用入口；这个 contract 守住截图里的
    // 核心视觉与交互不变量，避免后续又回到窄卡片、预填邀请码或不可见主按钮。
    const source = readProjectFile("src/components/auth/invite-code-form.tsx");

    expect(source).toContain('titleClassName="text-5xl"');
    expect(source).toContain('subtitleClassName="text-base sm:text-lg"');
    expect(source).toContain('const [code, setCode] = useState("");');
    expect(source).toContain("<OnboardingPanel>");
    expect(source).toContain('style={{ background: "linear-gradient(90deg, var(--brand-start), var(--brand-end))" }}');
    expect(source).not.toContain('showLanguageSwitcher={false}');
    expect(source).not.toContain('const [code, setCode] = useState("KEEYA2026");');
    expect(source).not.toContain("from-[#5b36f1]");
  });

  it("keeps the demo magic-link invite page on the same public invite shell", () => {
    // Demo 邀请发送页和邀请码验证页同属 public invite 族；两者共享外层白色认证卡片。
    // 表单区不再自己制造强阴影内卡，避免出现“卡片套卡片”的视觉噪音。
    const source = readProjectFile("src/components/demo/demo-invite-form.tsx");

    expect(source).not.toContain('showLanguageSwitcher={false}');
    expect(source).toContain("<OnboardingPanel>");
    expect(source).not.toContain('className="max-w-[20rem] p-6 sm:max-w-[42rem] sm:p-12"');
    expect(source).toContain('style={{ background: "linear-gradient(90deg, var(--brand-start), var(--brand-end))" }}');
    expect(source).not.toContain("inviteCode");
    expect(source).not.toContain("magicLinkUrl");
    expect(source).not.toContain("from-[#5b36f1]");
  });
});

describe("public auth routing", () => {
  it("keeps the activation page as the single route for invitation validation and company setup", () => {
    const activatePage = readProjectFile("src/app/activate/page.tsx");
    const routerSource = readProjectFile("src/router/app-router.tsx");

    // 激活和 company setup 必须由同一个 /activate 页面状态机承接；
    // 路由层如果再暴露 /setup/company，会让同一邀请码验证链路出现两个入口。
    expect(activatePage).toContain("ActivationFlow");
    expect(routerSource).toContain('path="/activate"');
    expect(routerSource).not.toContain("/setup/company");
  });

  it("supports login magic links from query parameters", () => {
    const source = readProjectFile("src/components/auth/email-login-form.tsx");

    expect(source).toContain("initialMagicLinkToken");
    expect(source).toContain("challengeType: \"magic_link\"");
  });
});
