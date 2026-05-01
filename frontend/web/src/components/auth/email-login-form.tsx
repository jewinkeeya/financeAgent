"use client";

import { FormEvent, useEffect, useId, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Button, Input } from "@keeya/ui";

import { submitEmailLogin } from "@/auth/auth-api";
import { useAuth } from "@/auth/auth-provider";
import {
  KeeyaOnboardingShell,
  OnboardingPanel,
  PanelMeta,
  StatusText,
} from "@/components/auth/keeya-onboarding-shell";
import { useTranslations } from "@/i18n/i18n-provider";
import { getEmailLoginError } from "@/lib/auth-onboarding";

type SubmitState =
  | { status: "idle" }
  | { status: "notice"; message: string }
  | { status: "submitting" }
  | { status: "success"; message: string }
  | { status: "error"; message: string };

type SubmitAction = "idle" | "login" | "send_code";

type EmailLoginFormProps = {
  initialEmail?: string;
  initialMagicLinkToken?: string;
  nextPath?: string;
};

const SEND_CODE_UI_COUNTDOWN_SECONDS = 60;

export function EmailLoginForm({
  initialEmail,
  initialMagicLinkToken,
  nextPath,
}: EmailLoginFormProps) {
  const navigate = useNavigate();
  const { refreshAuthContext } = useAuth();
  const t = useTranslations("auth.login");
  const emailId = useId();
  const codeId = useId();
  // PRD06 要求非首次用户走已绑定邮箱验证码登录。本页固定展示“邮箱、验证码+发送、
  // 登录”三段，让用户一眼理解流程，同时避免邮件登录链接、邀请码和邮箱登录入口混在一起。
  const [email, setEmail] = useState(initialEmail ?? "");
  const [code, setCode] = useState("");
  const [previewCode, setPreviewCode] = useState<string | null>(null);
  const [sendCodeCountdownUntil, setSendCodeCountdownUntil] = useState<string | null>(null);
  const [cooldownRemainingSeconds, setCooldownRemainingSeconds] = useState(0);
  const [submitState, setSubmitState] = useState<SubmitState>({ status: "idle" });
  const [submitAction, setSubmitAction] = useState<SubmitAction>("idle");
  const isSubmitting = submitState.status === "submitting";
  const isSendingCode = isSubmitting && submitAction === "send_code";
  const isLoggingIn = isSubmitting && submitAction === "login";
  const isSendCodeCoolingDown = cooldownRemainingSeconds > 0;

  useEffect(() => {
    if (!initialEmail || !initialMagicLinkToken) {
      return;
    }

    void submitMagicLink(initialEmail, initialMagicLinkToken);
    // Magic Link 自动登录只触发一次，后续状态都交给后端 session 校验。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialEmail, initialMagicLinkToken]);

  useEffect(() => {
    if (!sendCodeCountdownUntil) {
      setCooldownRemainingSeconds(0);
      return;
    }
    const activeCountdownUntil = sendCodeCountdownUntil;

    // 这里的倒计时只是“刚刚点过发送”的本地 UX 锁，避免按钮立刻回到可点状态；
    // 后端真实冷却和验证码有效期不返回给前端，也不由这个计时器决定。
    function refreshCooldown() {
      const nextRemaining = Math.max(0, Math.ceil((Date.parse(activeCountdownUntil) - Date.now()) / 1000));
      setCooldownRemainingSeconds(nextRemaining);
      if (nextRemaining === 0) {
        setSendCodeCountdownUntil(null);
      }
    }

    refreshCooldown();
    const timer = window.setInterval(refreshCooldown, 1000);
    return () => window.clearInterval(timer);
  }, [sendCodeCountdownUntil]);

  function getEmailValidationMessage() {
    // 明显非法的邮箱先在前端挡住；账号是否存在仍交给后端用模糊响应处理，
    // 这样不会因为前端校验暴露企业成员邮箱是否已同步入库。
    return getEmailLoginError(email, "") ? t("errorInvalidEmail") : null;
  }

  async function requestVerificationCode() {
    if (isSendCodeCoolingDown) {
      return;
    }

    const emailError = getEmailValidationMessage();
    if (emailError) {
      setSubmitState({ status: "error", message: emailError });
      return;
    }

    setSubmitAction("send_code");
    setSubmitState({ status: "submitting" });

    try {
      const payload = await submitEmailLogin({
        email,
        code: "",
        challengeType: "email_code",
      });

      if (payload.status === "challenge_sent") {
        setPreviewCode(payload.previewCode ?? null);
        setSendCodeCountdownUntil(buildSendCodeCountdownUntil());
        setCode("");
        setSubmitState({ status: "notice", message: payload.message });
        return;
      }

      if (payload.status === "authenticated") {
        await refreshAuthContext();
        setSubmitState({ status: "success", message: t("signedIn", { email: payload.email }) });
        // 中文注释：后端登录响应只知道“默认成功落点”，并不知道前端当前是从哪条
        // 受保护路由跳过来的。这里优先使用登录页保留下来的 `nextPath`，
        // 让 Teams Tab 这类 iframe 场景在鉴权完成后回到原始页面而不是 dashboard。
        navigate(nextPath ?? payload.nextPath);
        return;
      }

      setSubmitState({ status: "error", message: payload.message });
    } catch {
      setSubmitState({
        status: "error",
        message: t("errorServiceUnavailable"),
      });
    } finally {
      setSubmitAction("idle");
    }
  }

  async function submitLogin() {
    const emailError = getEmailValidationMessage();
    if (emailError) {
      setSubmitState({ status: "error", message: emailError });
      return;
    }

    // 底部登录按钮只做“验证码校验并登录”，不再隐式发送新验证码；
    // 这样不会因为用户漏填 code 而刷新旧验证码，流程也和截图里的三段式表单一致。
    if (!code.trim()) {
      setSubmitState({ status: "error", message: t("errorCodeRequired") });
      return;
    }

    setSubmitAction("login");
    setSubmitState({ status: "submitting" });

    try {
      const payload = await submitEmailLogin({
        email,
        code,
        challengeType: "email_code",
      });

      if (payload.status === "challenge_sent") {
        setPreviewCode(payload.previewCode ?? null);
        setSendCodeCountdownUntil(buildSendCodeCountdownUntil());
        setSubmitState({ status: "notice", message: payload.message });
        return;
      }

      if (payload.status === "authenticated") {
        await refreshAuthContext();
        setSubmitState({ status: "success", message: t("signedIn", { email: payload.email }) });
        navigate(nextPath ?? payload.nextPath);
        return;
      }

      setSubmitState({ status: "error", message: payload.message });
    } catch {
      setSubmitState({
        status: "error",
        message: t("errorServiceUnavailable"),
      });
    } finally {
      setSubmitAction("idle");
    }
  }

  async function submitMagicLink(nextEmail: string, nextToken: string) {
    setSubmitAction("login");
    setSubmitState({ status: "submitting" });

    try {
      const payload = await submitEmailLogin({
        challengeType: "magic_link",
        email: nextEmail,
        magicLinkToken: nextToken,
      });

      if (payload.status === "authenticated") {
        await refreshAuthContext();
        setSubmitState({ status: "success", message: t("signedIn", { email: payload.email }) });
        navigate(nextPath ?? payload.nextPath);
        return;
      }

      if (payload.status === "challenge_sent") {
        setPreviewCode(payload.previewCode ?? null);
        setSendCodeCountdownUntil(buildSendCodeCountdownUntil());
        setSubmitState({ status: "notice", message: payload.message });
        return;
      }

      setSubmitState({ status: "error", message: payload.message });
    } catch {
      setSubmitState({
        status: "error",
        message: t("errorServiceUnavailable"),
      });
    } finally {
      setSubmitAction("idle");
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await submitLogin();
  }

  function resetStatus() {
    if (submitState.status !== "idle") {
      setSubmitState({ status: "idle" });
    }
  }

  return (
    <KeeyaOnboardingShell eyebrow={t("eyebrow")} subtitle={t("subtitle")}>
      <OnboardingPanel>
        <PanelMeta label={t("metaLabel")} text={t("metaText")} />

        <form className="grid gap-5" onSubmit={handleSubmit}>
          <div className="grid gap-3">
            <label className="text-sm font-bold text-[#2d335f]" htmlFor={emailId}>
              {t("workEmail")}
            </label>
            <Input
              autoComplete="email"
              className="min-h-14 border-[#dfe6f2] bg-white px-5 text-base placeholder:text-[#9aa4bd]"
              disabled={isSubmitting}
              id={emailId}
              inputMode="email"
              onChange={(event) => {
                setEmail(event.target.value);
                setCode("");
                setPreviewCode(null);
                setSendCodeCountdownUntil(null);
                resetStatus();
              }}
              placeholder={t("emailPlaceholder")}
              type="email"
              value={email}
            />
          </div>

          <div className="grid gap-3">
            <label className="text-sm font-bold text-[#2d335f]" htmlFor={codeId}>
              {t("verificationCode")}
            </label>
            <div className="grid grid-cols-[minmax(0,1fr)_8.5rem] gap-3">
              <Input
                autoComplete="one-time-code"
                className="min-h-14 border-[#dfe6f2] bg-white px-5 text-base placeholder:text-[#9aa4bd]"
                disabled={isSubmitting}
                id={codeId}
                inputMode="numeric"
                onChange={(event) => {
                  setCode(event.target.value);
                  resetStatus();
                }}
                placeholder={t("codePlaceholder")}
                value={code}
              />
              <Button
                className="min-h-14 border-[color:var(--brand-end)] text-base text-[color:var(--brand-end)] hover:bg-surface"
                disabled={isSubmitting || isSendCodeCoolingDown}
                onClick={requestVerificationCode}
                size="lg"
                type="button"
                variant="outline"
              >
                {isSendingCode
                  ? t("sendingCode")
                  : isSendCodeCoolingDown
                    ? t("resendCountdown", { seconds: cooldownRemainingSeconds })
                    : t("sendCode")}
              </Button>
            </div>
          </div>

          {/* 这里不能继续把渐变写成 `bg-[linear-gradient(...)]`：
              该 class 在当前构建产物里会被 purge，且 twMerge 会顺手把共享 Button
              自带的 `bg-gradient-to-r` 合并掉，最终退化成白底白字。显式 style
              继续复用同一组 brand token，才能保证登录主 CTA 在 `/login` 稳定可见。 */}
          <Button
            className="min-h-14 w-full border-transparent text-base text-white hover:border-transparent"
            disabled={isSubmitting}
            size="lg"
            style={{ background: "linear-gradient(90deg, var(--brand-start), var(--brand-end))" }}
            type="submit"
          >
            <span>{isLoggingIn ? t("loggingIn") : t("loginButton")}</span>
            <svg aria-hidden="true" className="h-4 w-4" fill="none" viewBox="0 0 16 16">
              <path d="m6 3.5 4 4-4 4" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.8" />
            </svg>
          </Button>

          <div aria-live="polite" className="min-h-10 text-center">
            {submitState.status === "idle" || submitState.status === "submitting" ? (
              <StatusText kind="idle">
                {previewCode ? t("previewCode", { code: previewCode }) : t("helper")}
              </StatusText>
            ) : null}
            {submitState.status === "notice" ? (
              <div className="grid gap-2">
                <StatusText kind="idle">{submitState.message}</StatusText>
                {previewCode ? <StatusText kind="idle">{t("previewCode", { code: previewCode })}</StatusText> : null}
              </div>
            ) : null}
            {submitState.status === "success" ? (
              <div className="grid gap-2">
                <StatusText kind="idle">{submitState.message}</StatusText>
                {previewCode ? <StatusText kind="idle">{t("previewCode", { code: previewCode })}</StatusText> : null}
              </div>
            ) : null}
            {submitState.status === "error" ? <StatusText kind="error">{submitState.message}</StatusText> : null}
          </div>
        </form>
      </OnboardingPanel>
    </KeeyaOnboardingShell>
  );
}

function buildSendCodeCountdownUntil() {
  // 产品层倒计时只表达“按钮刚被使用过”，使用固定本地窗口；
  // 服务端冷却次数和验证码有效期继续留在后端状态机内。
  return new Date(Date.now() + SEND_CODE_UI_COUNTDOWN_SECONDS * 1000).toISOString();
}
