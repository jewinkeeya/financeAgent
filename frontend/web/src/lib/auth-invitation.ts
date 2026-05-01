export type InvitationIssueErrorCode =
  | "invalid_email"
  | "already_activated"
  | "rate_limited"
  | "send_failed";

export type InvitationIssueResult =
  | {
      status: "sent";
      email: string;
      message: string;
      deliveryMode: "email" | "magic_link";
      inviteCode?: string | null;
      magicLinkUrl?: string | null;
    }
  | {
      status: "failed";
      reason: InvitationIssueErrorCode;
      message: string;
    };

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export function normalizeInviteEmail(value: string) {
  return value.trim().toLowerCase();
}

export function isValidInviteEmail(value: string) {
  return EMAIL_PATTERN.test(normalizeInviteEmail(value));
}

export function getInviteErrorMessage(reason: InvitationIssueErrorCode) {
  const messages: Record<InvitationIssueErrorCode, string> = {
    already_activated: "This company has already been activated.",
    invalid_email: "Enter a valid company manager email.",
    rate_limited: "Too many invitation attempts. Try again later.",
    send_failed: "The mail service could not send the invitation. Try again later.",
  };

  return messages[reason];
}
