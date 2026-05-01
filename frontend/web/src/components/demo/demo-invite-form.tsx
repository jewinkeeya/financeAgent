"use client";

import { FormEvent, useId, useState } from "react";
import { Button, Input } from "@keeya/ui";

import {
  KeeyaOnboardingShell,
  OnboardingPanel,
  PanelMeta,
  StatusText,
} from "@/components/auth/keeya-onboarding-shell";
import { useTranslations } from "@/i18n/i18n-provider";
import {
  getInviteErrorMessage,
  isValidInviteEmail,
  normalizeInviteEmail,
} from "@/lib/auth-invitation";
import { issueCompanyInvitation } from "@/auth/auth-api";

type SubmitState =
  | { status: "idle" }
  | { status: "submitting" }
  | {
      status: "success";
      email: string;
      message: string;
    }
  | { status: "error"; message: string };

export function DemoInviteForm() {
  const t = useTranslations("auth.demoInvite");
  const emailId = useId();
  const [email, setEmail] = useState("");
  const [submitState, setSubmitState] = useState<SubmitState>({ status: "idle" });

  const isSubmitting = submitState.status === "submitting";

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    const normalizedEmail = normalizeInviteEmail(email);

    if (!isValidInviteEmail(normalizedEmail)) {
      setSubmitState({ status: "error", message: getInviteErrorMessage("invalid_email") });
      return;
    }

    setSubmitState({ status: "submitting" });

    try {
      const payload = await issueCompanyInvitation(normalizedEmail);

      if (payload.status === "sent") {
        setSubmitState({
          status: "success",
          email: payload.email,
          message: payload.message,
        });
        return;
      }

      setSubmitState({ status: "error", message: payload.message });
    } catch {
      setSubmitState({
        status: "error",
        message: getInviteErrorMessage("send_failed"),
      });
    }
  }

  return (
    <KeeyaOnboardingShell
      eyebrow={t("eyebrow")}
      subtitleClassName="text-base sm:text-lg"
      titleClassName="text-5xl"
    >
      <OnboardingPanel>
        <PanelMeta label={t("metaLabel")} text={t("metaText")} />

        <form className="grid gap-6" onSubmit={handleSubmit}>
          <div className="grid gap-3">
            <label className="text-sm font-bold text-[#2d335f]" htmlFor={emailId}>
              {t("emailLabel")}
            </label>
            <Input
              autoComplete="email"
              className="min-h-16 border-[#dfe6f2] bg-white px-5 text-base placeholder:text-[#9aa4bd]"
              disabled={isSubmitting}
              id={emailId}
              inputMode="email"
              onChange={(event) => {
                setEmail(event.target.value);
                if (submitState.status !== "idle") {
                  setSubmitState({ status: "idle" });
                }
              }}
              placeholder={t("emailPlaceholder")}
              type="email"
              value={email}
            />
          </div>

          {/* Demo 邀请发送页与邀请码页共用同一个 public invite 视觉规格；
              inline style 只读取已有 brand token，避免复杂 Tailwind 渐变类生成失败后主按钮变成白底白字。 */}
          <Button
            className="min-h-16 w-full border-transparent text-base text-white shadow-brand hover:border-transparent"
            disabled={isSubmitting}
            size="lg"
            style={{ background: "linear-gradient(90deg, var(--brand-start), var(--brand-end))" }}
            type="submit"
          >
            <span>{isSubmitting ? t("sending") : t("button")}</span>
            <svg aria-hidden="true" className="h-4 w-4" fill="none" viewBox="0 0 16 16">
              <path d="m6 3.5 4 4-4 4" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.8" />
            </svg>
          </Button>

          <div aria-live="polite" className="min-h-10 text-center">
            {submitState.status === "idle" || submitState.status === "submitting" ? (
              <StatusText kind="idle">{t("idle")}</StatusText>
            ) : null}
            {submitState.status === "success" ? (
              <div className="grid gap-2">
                <StatusText kind="success">{submitState.message}</StatusText>
              </div>
            ) : null}
            {submitState.status === "error" ? <StatusText kind="error">{submitState.message}</StatusText> : null}
          </div>
        </form>
      </OnboardingPanel>
    </KeeyaOnboardingShell>
  );
}
