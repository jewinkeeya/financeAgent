import type { AuthSessionContext } from "@keeya/contracts";

import type { ActivationLocator } from "@/auth/activation-locator";
import type { LocaleCode } from "@/i18n/locales";
import {
  getEmailLoginError,
  getInviteCodeErrorMessage,
  normalizeInviteCode,
  type CompanyActivationResult,
  type EmailLoginResult,
  type InvitationValidationResult,
} from "@/lib/auth-onboarding";
import {
  getInviteErrorMessage,
  type InvitationIssueResult,
} from "@/lib/auth-invitation";
import { ApiError, clearStoredSessionId, requestJson, storeSessionId } from "@/lib/api-client";

type InvitationIssueResponse = {
  // 后端成功响应会携带真实 code/link 给平台运营人工兜底；当前 demo 表单
  // 只展示发送结果，因此这些字段只保留在响应类型中，避免误当成页面跳转状态。
  delivery_status: "sent" | "failed";
  invite_code: string;
  magic_link_url: string;
  status: "issued";
  target_email: string;
};

type InvitationResolveResponse = {
  company_id?: string | null;
  expires_at: string;
  target_email: string;
};

type SessionIssueResponse = {
  email: string;
  expires_at: string;
  session_id: string;
};

type TeamsTabSessionBootstrapResponse = SessionIssueResponse & {
  matched_by: "email" | "tid_oid";
  status: "authenticated";
};

type LoginChallengeIssueResponse = {
  email: string;
};

export async function issueCompanyInvitation(email: string): Promise<InvitationIssueResult> {
  try {
    const payload = await requestJson<InvitationIssueResponse>("/auth/invitations/issue", {
      body: {
        delivery_mode: "magic_link",
        target_email: email,
      },
      method: "POST",
    });

    return {
      status: "sent",
      email: payload.target_email,
      deliveryMode: "magic_link",
      inviteCode: payload.invite_code,
      magicLinkUrl: payload.magic_link_url,
      message:
        payload.delivery_status === "failed"
          ? "Invitation created. Email delivery needs manual follow-up."
          : "Invitation created.",
    };
  } catch (error) {
    return {
      status: "failed",
      reason: "send_failed",
      message: error instanceof Error ? error.message : getInviteErrorMessage("send_failed"),
    };
  }
}

export async function validateInvitationLocator(input: {
  code?: string;
  magicLinkToken?: string;
}): Promise<InvitationValidationResult> {
  const normalizedCode = normalizeInviteCode(input.code ?? "");
  const magicLinkToken = input.magicLinkToken?.trim() ?? "";

  if (!normalizedCode && !magicLinkToken) {
    return {
      status: "failed",
      reason: "invalid_code",
      message: getInviteCodeErrorMessage("invalid_code"),
    };
  }

  try {
    await requestJson<InvitationResolveResponse>("/auth/invitations/resolve", {
      body: {
        invite_code: normalizedCode || null,
        magic_link_token: magicLinkToken || null,
      },
      method: "POST",
    });

    return {
      status: "valid",
      code: normalizedCode || null,
      message: "Invitation is valid.",
      nextPath: "/activate",
      validationMode: "backend",
    };
  } catch (error) {
    return {
      status: "failed",
      reason: mapInvitationError(error),
      message: error instanceof Error ? error.message : getInviteCodeErrorMessage("service_unavailable"),
    };
  }
}

export async function completeCompanyActivation(input: {
  activationLocator: ActivationLocator;
  companyName: string;
  companyScaleCode: string;
  consentAgreed: boolean;
  defaultLocale: LocaleCode;
  mainBusinessCode: string;
}): Promise<CompanyActivationResult> {
  try {
    const payload = await requestJson<SessionIssueResponse>("/auth/activations/complete", {
      body: {
        [input.activationLocator.type]: input.activationLocator.value,
        company_name: input.companyName.trim(),
        company_scale_code: input.companyScaleCode,
        consent_agreed: input.consentAgreed,
        default_locale: input.defaultLocale,
        main_business_code: input.mainBusinessCode,
      },
      method: "POST",
    });

    storeSessionId(payload.session_id);

    return {
      // AI 编辑注释：激活完成后不要再直接把所有角色送去 Dashboard。
      // 这里只返回稳定的 workspace 根路径 `/app`，让前端在 session 已建立后
      // 依据真实 auth context 重新判定 landing，避免 employee / department_head
      // 进入无权限页面。
      status: "created",
      companyName: input.companyName.trim(),
      companyScaleCode: input.companyScaleCode,
      mainBusinessCode: input.mainBusinessCode,
      nextPath: "/app",
      activationMode: "backend",
    };
  } catch (error) {
    return {
      status: "failed",
      message: error instanceof Error ? error.message : "Company profile could not be created. Please retry.",
    };
  }
}

export async function submitEmailLogin(input: {
  challengeType: "email_code" | "magic_link";
  code?: string;
  email: string;
  magicLinkToken?: string;
}): Promise<EmailLoginResult> {
  const email = input.email.trim().toLowerCase();
  const code = input.code?.trim() ?? "";
  const magicLinkToken = input.magicLinkToken?.trim() ?? "";
  const emailValidationError = getEmailLoginError(email, code);

  if (emailValidationError) {
    return {
      status: "failed",
      message: emailValidationError,
    };
  }

  try {
    if (input.challengeType === "magic_link" && !magicLinkToken) {
      const payload = await requestJson<LoginChallengeIssueResponse>("/auth/login-challenges/issue", {
        body: {
          challenge_type: "magic_link",
          email,
        },
        method: "POST",
      });

      return {
        status: "challenge_sent",
        email: payload.email,
        message: "If the account exists, a magic link has been issued.",
        challengeMode: "magic_link",
      };
    }

    if (input.challengeType === "email_code" && !code) {
      const payload = await requestJson<LoginChallengeIssueResponse>("/auth/login-challenges/issue", {
        body: {
          challenge_type: "email_code",
          email,
        },
        method: "POST",
      });

      return {
        status: "challenge_sent",
        email: payload.email,
        message: "If the account exists, a verification code has been issued.",
        challengeMode: "email_code",
      };
    }

    const payload = await requestJson<SessionIssueResponse>("/auth/login-challenges/verify", {
      body: {
        challenge_type: input.challengeType,
        code: input.challengeType === "email_code" ? code : null,
        email,
        magic_link_token: input.challengeType === "magic_link" ? magicLinkToken : null,
      },
      method: "POST",
    });

    storeSessionId(payload.session_id);

    return {
      // AI 编辑注释：登录成功响应同样只声明 `/app` 这个稳定入口。
      // 实际首页由 `/app` 索引页根据角色和动作再二次分流，确保 finance 默认落 Pending，
      // owner 默认落 Dashboard，其它角色不会被错误送到无权限看板。
      status: "authenticated",
      email: payload.email,
      nextPath: "/app",
      authMode: "backend",
    };
  } catch (error) {
    return {
      status: "failed",
      message: error instanceof Error ? error.message : "Login service is temporarily unavailable.",
    };
  }
}

export async function fetchAuthContext() {
  return requestJson<AuthSessionContext>("/auth/context", {
    method: "GET",
  });
}

export async function bootstrapTeamsTabSession(input: { ssoToken: string }) {
  const payload = await requestJson<TeamsTabSessionBootstrapResponse>(
    "/auth/teams/tab-session/bootstrap",
    {
      body: {
        sso_token: input.ssoToken,
      },
      headers: {
        // 中文注释：Teams Tab 可能和浏览器工作台共用同一份 localStorage。
        // 自动建会话时必须忽略旧的 Web session header，确保真正决定身份的是
        // 当前 Teams SSO token，而不是浏览器里残留的上一次登录态。
        "X-Keeya-Session-Id": "",
      },
      method: "POST",
    },
  );

  storeSessionId(payload.session_id);
  return payload;
}

export async function logout() {
  try {
    await requestJson("/auth/logout", {
      method: "POST",
    });
  } finally {
    clearStoredSessionId();
  }
}

function mapInvitationError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 409) {
      return "used_code";
    }
    if (error.status === 410) {
      return "expired_code";
    }
    if (error.status === 404 || error.status === 400) {
      return "invalid_code";
    }
  }

  return "service_unavailable";
}
