import { useSearchParams } from "react-router-dom";

import { ActivationFlow } from "@/components/auth/activation-flow";

export default function ActivatePage() {
  const [searchParams] = useSearchParams();

  return (
    <ActivationFlow
      initialInviteCode={searchParams.get("invite_code") ?? undefined}
      initialMagicLinkToken={searchParams.get("token") ?? undefined}
    />
  );
}
