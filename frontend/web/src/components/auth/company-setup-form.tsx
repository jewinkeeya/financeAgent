"use client";

import { FormEvent, useId, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Button, Input } from "@keeya/ui";

import type { ActivationLocator } from "@/auth/activation-locator";
import { completeCompanyActivation } from "@/auth/auth-api";
import { KeeyaOnboardingShell, OnboardingPanel, StatusText } from "@/components/auth/keeya-onboarding-shell";
import { CompanyIndustryCascader } from "@/components/workspace/company-industry-cascader";
import { CompanyScaleSelector } from "@/components/workspace/company-scale-selector";
import { useAuth } from "@/auth/auth-provider";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import { type CompanyScaleCode, type LocaleCode } from "@/lib/company-profile-types";
import { isCompanySetupComplete } from "@/lib/auth-onboarding";

type SubmitState =
  | { status: "idle" }
  | { status: "submitting" }
  | { status: "success"; message: string }
  | { status: "error"; message: string };

type CompanySetupFormProps = {
  activationLocator: ActivationLocator;
};

export function CompanySetupForm({ activationLocator }: CompanySetupFormProps) {
  const navigate = useNavigate();
  const { refreshAuthContext } = useAuth();
  const locale = useLocale() as LocaleCode;
  const t = useTranslations("auth.setup");
  const companyNameId = useId();
  const [companyName, setCompanyName] = useState("");
  const [consentAgreed, setConsentAgreed] = useState(false);
  const [companyScaleCode, setCompanyScaleCode] = useState<CompanyScaleCode | "">("");
  const [mainBusinessCode, setMainBusinessCode] = useState("");
  const [submitState, setSubmitState] = useState<SubmitState>({ status: "idle" });

  const isComplete = isCompanySetupComplete({ companyName, companyScaleCode, mainBusinessCode });
  const isSubmitting = submitState.status === "submitting";

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (!isComplete) {
      setSubmitState({ status: "error", message: t("defaultError") });
      return;
    }

    if (!consentAgreed) {
      setSubmitState({ status: "error", message: t("errorConsentRequired") });
      return;
    }

    setSubmitState({ status: "submitting" });

    try {
      const payload = await completeCompanyActivation({
        activationLocator,
        companyName,
        companyScaleCode,
        consentAgreed,
        defaultLocale: locale,
        mainBusinessCode,
      });

      if (payload.status === "created") {
        await refreshAuthContext();
        setSubmitState({ status: "success", message: t("readyMessage", { companyName: payload.companyName }) });
        navigate(payload.nextPath);
        return;
      }

      setSubmitState({ status: "error", message: payload.message });
    } catch {
      setSubmitState({ status: "error", message: t("defaultError") });
    }
  }

  function resetStatus() {
    if (submitState.status !== "idle") {
      setSubmitState({ status: "idle" });
    }
  }

  return (
    <KeeyaOnboardingShell
      eyebrow={isComplete ? t("eyebrowReady") : t("eyebrowDraft")}
      subtitle={t("subtitle")}
      subtitleClassName="text-base sm:text-lg"
      title={t("title")}
      titleClassName="text-3xl sm:text-5xl"
    >
      <OnboardingPanel>
        <p className="rounded-md bg-[#f7f9fe] px-4 py-3 text-sm font-semibold text-[#7f8aa6]">{t("notice")}</p>

        <form className="mt-6 grid gap-5" onSubmit={handleSubmit}>
          <div className="grid gap-3">
            <label className="text-sm font-bold text-[#2d335f]" htmlFor={companyNameId}>
              {t("companyName")}
            </label>
            <Input
              className="min-h-14 border-[#dfe6f2] bg-white px-5 text-base placeholder:text-[#9aa4bd]"
              disabled={isSubmitting}
              id={companyNameId}
              onChange={(event) => {
                setCompanyName(event.target.value);
                resetStatus();
              }}
              placeholder={t("companyNamePlaceholder")}
              value={companyName}
            />
          </div>

          <div className="grid gap-3">
            <div className="flex items-center justify-between gap-3">
              <label className="text-sm font-bold text-[#2d335f]">{t("business")}</label>
              <span className="text-xs font-semibold text-[#7f8aa6]">{t("businessHint")}</span>
            </div>
            <CompanyIndustryCascader
              locale={locale}
              onChange={(nextCode) => {
                setMainBusinessCode(nextCode);
                resetStatus();
              }}
              value={mainBusinessCode}
            />
          </div>

          <div className="grid gap-3">
            <div className="flex items-center justify-between gap-3">
              <label className="text-sm font-bold text-[#2d335f]">{t("scale")}</label>
              <span className="text-xs font-semibold text-[#7f8aa6]">{t("scaleHint")}</span>
            </div>
            <CompanyScaleSelector
              locale={locale}
              onChange={(nextCode) => {
                setCompanyScaleCode(nextCode);
                resetStatus();
              }}
              value={companyScaleCode}
            />
          </div>

          <label className="flex items-start gap-3 rounded-md border border-[#dfe6f2] bg-white px-4 py-3 text-sm text-[#4f5a78]">
            <input
              checked={consentAgreed}
              className="mt-1 h-4 w-4 rounded border-[#c7d2ea] text-[#5b36f1]"
              disabled={isSubmitting}
              onChange={(event) => {
                setConsentAgreed(event.target.checked);
                resetStatus();
              }}
              type="checkbox"
            />
            <span>{t("consent")}</span>
          </label>

          {/* 公司初始化页和 `/login` 共用同一颗主 CTA 视觉语言；
              这里同样改成显式 style，避免被 purge 的渐变 utility 让激活按钮退化成白底。 */}
          <Button
            className="min-h-14 w-full border-transparent text-base text-white hover:border-transparent"
            disabled={!isComplete || !consentAgreed || isSubmitting}
            size="lg"
            style={{ background: "linear-gradient(90deg, var(--brand-start), var(--brand-end))" }}
            type="submit"
          >
            <span>{isSubmitting ? t("creating") : t("button")}</span>
            <svg aria-hidden="true" className="h-4 w-4" fill="none" viewBox="0 0 16 16">
              <path d="m6 3.5 4 4-4 4" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.8" />
            </svg>
          </Button>

          <div aria-live="polite" className="min-h-10 text-center">
            {submitState.status === "success" ? <StatusText kind="success">{submitState.message}</StatusText> : null}
            {submitState.status === "error" ? <StatusText kind="error">{submitState.message}</StatusText> : null}
          </div>
        </form>
      </OnboardingPanel>
    </KeeyaOnboardingShell>
  );
}
