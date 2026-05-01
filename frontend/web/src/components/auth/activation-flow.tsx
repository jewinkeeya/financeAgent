"use client";

import { useMemo, useState } from "react";

import type { ActivationLocator } from "@/auth/activation-locator";
import { CompanySetupForm } from "@/components/auth/company-setup-form";
import { InviteCodeForm } from "@/components/auth/invite-code-form";

type ActivationStage = "code_entry" | "resolving" | "company_setup" | "invalid";

type ActivationFlowProps = {
  initialInviteCode?: string;
  initialMagicLinkToken?: string;
};

export function ActivationFlow({ initialInviteCode, initialMagicLinkToken }: ActivationFlowProps) {
  const [stage, setStage] = useState<ActivationStage>(
    initialMagicLinkToken || initialInviteCode ? "resolving" : "code_entry",
  );
  const [activationLocator, setActivationLocator] = useState<ActivationLocator | null>(null);

  const invitationProps = useMemo(
    () => ({
      initialInviteCode,
      initialMagicLinkToken,
    }),
    [initialInviteCode, initialMagicLinkToken],
  );

  if (stage === "company_setup" && activationLocator) {
    return <CompanySetupForm activationLocator={activationLocator} />;
  }

  return (
    <InviteCodeForm
      {...invitationProps}
      onResolved={(locator) => {
        setActivationLocator(locator);
        setStage("company_setup");
      }}
      onStageChange={(nextStage) => {
        setStage(nextStage);
      }}
    />
  );
}
