export type InviteCodeErrorCode = "invalid_code" | "used_code" | "expired_code" | "service_unavailable";

export type InvitationValidationResult =
  | {
      status: "valid";
      code?: string | null;
      message: string;
      nextPath: "/activate";
      validationMode: "backend";
    }
  | {
      status: "failed";
      reason: InviteCodeErrorCode;
      message: string;
    };

export type CompanyActivationResult =
  | {
      status: "created";
      companyName: string;
      companyScaleCode: string;
      mainBusinessCode: string;
      nextPath: "/app";
      activationMode: "backend";
    }
  | {
      status: "failed";
      message: string;
    };

export type EmailLoginResult =
  | {
      status: "challenge_sent";
      email: string;
      message: string;
      challengeMode: "email_code" | "magic_link";
      previewCode?: string | null;
      previewMagicLinkUrl?: string | null;
    }
  | {
      status: "authenticated";
      email: string;
      nextPath: "/app";
      authMode: "backend";
    }
  | {
      status: "failed";
      message: string;
    };

export type CompanySetupPayload = {
  companyName: string;
  companyScaleCode: string;
  mainBusinessCode: string;
};

export function normalizeInviteCode(value: string) {
  return value.trim().toUpperCase();
}

export function getInviteCodeErrorMessage(reason: InviteCodeErrorCode) {
  const messages: Record<InviteCodeErrorCode, string> = {
    expired_code: "Invitation code has expired.",
    invalid_code: "Invitation code is invalid.",
    service_unavailable: "Validation service is temporarily unavailable.",
    used_code: "Invitation code has already been used.",
  };

  return messages[reason];
}

export function isCompanySetupComplete(payload: CompanySetupPayload) {
  return Boolean(payload.companyName.trim() && payload.companyScaleCode.trim() && payload.mainBusinessCode.trim());
}

export function getCompanySetupError(payload: CompanySetupPayload) {
  if (!payload.companyName.trim()) {
    return "Company name is required.";
  }

  if (!payload.mainBusinessCode.trim()) {
    return "Main business is required.";
  }

  if (!payload.companyScaleCode.trim()) {
    return "Company scale is required.";
  }

  if (payload.companyName.toLowerCase().includes("fail")) {
    return "Company profile could not be created. Please retry.";
  }

  return null;
}

export function getEmailLoginError(email: string, _code: string) {
  const normalizedEmail = email.trim().toLowerCase();

  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(normalizedEmail)) {
    return "Enter a valid work email.";
  }

  return null;
}
