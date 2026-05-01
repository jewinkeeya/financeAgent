"use client";

import { FormEvent, useEffect, useId, useRef, useState } from "react";
import { Button, Input } from "@keeya/ui";

import type { ActivationLocator } from "@/auth/activation-locator";
import { validateInvitationLocator } from "@/auth/auth-api";
import {
  KeeyaOnboardingShell,
  OnboardingPanel,
  PanelMeta,
  StatusText,
} from "@/components/auth/keeya-onboarding-shell";
import { useTranslations } from "@/i18n/i18n-provider";
import { getInviteCodeErrorMessage, normalizeInviteCode } from "@/lib/auth-onboarding";

type InvitationStage = "code_entry" | "resolving" | "invalid";

type InviteCodeFormProps = {
  initialInviteCode?: string;
  initialMagicLinkToken?: string;
  onResolved: (locator: ActivationLocator) => void;
  onStageChange?: (stage: InvitationStage, message?: string) => void;
};

function createActivationLocatorKey(input: { code?: string; magicLinkToken?: string }) {
  const normalizedCode = normalizeInviteCode(input.code ?? "");
  const magicLinkToken = input.magicLinkToken?.trim() ?? "";

  if (magicLinkToken) {
    return `magic_link_token:${magicLinkToken}`;
  }

  if (normalizedCode) {
    return `invite_code:${normalizedCode}`;
  }

  return null;
}

export function InviteCodeForm({
  initialInviteCode,
  initialMagicLinkToken,
  onResolved,
  onStageChange,
}: InviteCodeFormProps) {
  const t = useTranslations("auth.invite");
  const codeId = useId();
  const [code, setCode] = useState("");
  const [status, setStatus] = useState<InvitationStage>(initialMagicLinkToken || initialInviteCode ? "resolving" : "code_entry");
  const [message, setMessage] = useState<string>(initialMagicLinkToken ? t("magicLinkValidating") : t("idle"));
  const lastAutoResolvedLocatorKeyRef = useRef<string | null>(null);
  const isSubmitting = status === "resolving";

  useEffect(() => {
    const locatorKey = createActivationLocatorKey({
      code: initialInviteCode,
      magicLinkToken: initialMagicLinkToken,
    });

    if (!locatorKey) {
      return;
    }

    if (lastAutoResolvedLocatorKeyRef.current === locatorKey) {
      return;
    }

    // Query locator 的自动校验会在 React StrictMode/effect replay 下被重放；
    // 这里先记录本次 locator，再发请求，确保同一个 Magic Link 或 invite_code
    // 在页面挂载期间只触发一次 resolve，同时不影响用户后续手动输入新邀请码重试。
    lastAutoResolvedLocatorKeyRef.current = locatorKey;

    void submitLocator({
      code: initialInviteCode,
      magicLinkToken: initialMagicLinkToken,
    });
    // 这里不需要把 code 再写回 URL，激活页面只保留一份已解析上下文。
    // 解析成功后由上层切换到 company setup state。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialInviteCode, initialMagicLinkToken]);

  async function submitLocator(input: { code?: string; magicLinkToken?: string }) {
    const normalizedCode = normalizeInviteCode(input.code ?? "");
    const magicLinkToken = input.magicLinkToken?.trim() ?? "";

    if (!normalizedCode && !magicLinkToken) {
      const nextMessage = getInviteCodeErrorMessage("invalid_code");
      setStatus("invalid");
      setMessage(nextMessage);
      onStageChange?.("invalid", nextMessage);
      return;
    }

    setStatus("resolving");
    setMessage(magicLinkToken ? t("magicLinkValidating") : t("validating"));
    onStageChange?.("resolving", magicLinkToken ? t("magicLinkValidating") : t("validating"));

    try {
      const payload = await validateInvitationLocator({
        code: normalizedCode || undefined,
        magicLinkToken: magicLinkToken || undefined,
      });

      if (payload.status === "valid") {
        const locator: ActivationLocator = magicLinkToken
          ? { type: "magic_link_token", value: magicLinkToken }
          : { type: "invite_code", value: normalizedCode };

        onResolved(locator);
        return;
      }

      setStatus("invalid");
      setMessage(payload.message);
      onStageChange?.("invalid", payload.message);
    } catch {
      const nextMessage = getInviteCodeErrorMessage("service_unavailable");
      setStatus("invalid");
      setMessage(nextMessage);
      onStageChange?.("invalid", nextMessage);
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await submitLocator({ code });
  }

  return (
    <KeeyaOnboardingShell eyebrow={t("eyebrow")} subtitleClassName="text-base sm:text-lg" titleClassName="text-5xl">
      <OnboardingPanel>
        <PanelMeta label={t("metaLabel")} text={t("metaText")} />

        <form className="grid gap-6" onSubmit={handleSubmit}>
          <div className="grid gap-3">
            <label className="text-sm font-bold text-[#2d335f]" htmlFor={codeId}>
              {t("codeLabel")}
            </label>
            <Input
              autoComplete="one-time-code"
              className="min-h-16 border-[#dfe6f2] bg-white px-5 text-base uppercase placeholder:normal-case placeholder:text-[#9aa4bd]"
              disabled={isSubmitting}
              id={codeId}
              inputMode="text"
              onChange={(event) => {
                const nextCode = event.target.value;
                setCode(nextCode);
                if (status !== "code_entry") {
                  setStatus("code_entry");
                  setMessage(t("idle"));
                  onStageChange?.("code_entry", t("idle"));
                }
              }}
              placeholder={t("codePlaceholder")}
              value={code}
            />
          </div>

          <Button
            className="min-h-16 w-full border-transparent text-base text-white shadow-brand hover:border-transparent"
            disabled={isSubmitting}
            size="lg"
            style={{ background: "linear-gradient(90deg, var(--brand-start), var(--brand-end))" }}
            type="submit"
          >
            <span>{isSubmitting ? t("validating") : t("button")}</span>
            <svg aria-hidden="true" className="h-4 w-4" fill="none" viewBox="0 0 16 16">
              <path d="m6 3.5 4 4-4 4" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.8" />
            </svg>
          </Button>

          <div aria-live="polite" className="min-h-10 text-center">
            {status === "invalid" ? <StatusText kind="error">{message}</StatusText> : null}
            {status === "code_entry" ? <StatusText kind="idle">{message}</StatusText> : null}
            {status === "resolving" ? <StatusText kind="idle">{message}</StatusText> : null}
          </div>
        </form>
      </OnboardingPanel>
    </KeeyaOnboardingShell>
  );
}
