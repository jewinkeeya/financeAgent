import type { AuthSessionContext } from "@keeya/contracts";
import { afterEach, describe, expect, it, vi } from "vitest";

const bootstrapTeamsTabSession = vi.fn();
const fetchAuthContextOnceForSession = vi.fn();
const requestTeamsTabSsoToken = vi.fn();

vi.mock("@/auth/auth-api", () => ({
  bootstrapTeamsTabSession,
}));

vi.mock("@/auth/auth-context-request", () => ({
  fetchAuthContextOnceForSession,
}));

vi.mock("@/lib/teams-host", () => ({
  requestTeamsTabSsoToken,
}));

function buildAuthContext(): AuthSessionContext {
  return {
    actor: {
      id: "user_finance_1",
      is_current_node_actor: null,
      role: "finance",
      type: "user",
    },
    company: {
      id: "company_demo",
      name: "Demo Company",
    },
    permissions: {
      allowed_actions: ["task.view_self"],
      data_scope: "company_all",
      llm_view_scope: "authorized_detail",
      masking_policy: "none",
    },
    session: {
      channel: "team_bot",
      id: {
        channel: "team_bot",
        namespace: "teams",
        opaque_id: "session-1",
        raw: "teams:tab:session-1",
        subject: "tab",
      },
      request_source: "page_action",
      share_scope: null,
    },
    user: {
      email: "finance@example.com",
      id: "user_finance_1",
      name: "finance@example.com",
    },
  };
}

describe("Teams tab session restore", () => {
  afterEach(async () => {
    const { resetTeamsTabSessionRestoreForTests } = await import("@/auth/teams-tab-session");

    resetTeamsTabSessionRestoreForTests();
    bootstrapTeamsTabSession.mockReset();
    fetchAuthContextOnceForSession.mockReset();
    requestTeamsTabSsoToken.mockReset();
  });

  it("deduplicates concurrent Teams SSO bootstrap restores", async () => {
    const authContext = buildAuthContext();

    requestTeamsTabSsoToken.mockResolvedValue("teams-sso-token");
    bootstrapTeamsTabSession.mockResolvedValue({
      email: "finance@example.com",
      expires_at: "2026-04-21T12:00:00Z",
      matched_by: "tid_oid",
      session_id: "teams:tab:session-1",
      status: "authenticated",
    });
    fetchAuthContextOnceForSession.mockResolvedValue(authContext);

    const { restoreTeamsTabSession } = await import("@/auth/teams-tab-session");
    const [firstResult, secondResult] = await Promise.all([
      restoreTeamsTabSession(),
      restoreTeamsTabSession(),
    ]);

    expect(firstResult).toBe(authContext);
    expect(secondResult).toBe(authContext);
    expect(requestTeamsTabSsoToken).toHaveBeenCalledTimes(1);
    expect(bootstrapTeamsTabSession).toHaveBeenCalledTimes(1);
    expect(bootstrapTeamsTabSession).toHaveBeenCalledWith({
      ssoToken: "teams-sso-token",
    });
    expect(fetchAuthContextOnceForSession).toHaveBeenCalledTimes(1);
    expect(fetchAuthContextOnceForSession).toHaveBeenCalledWith("teams:tab:session-1");
  });

  it("restores an existing Teams tab session before requesting a fresh SSO token", async () => {
    const authContext = buildAuthContext();

    fetchAuthContextOnceForSession.mockResolvedValue(authContext);

    const { restoreTeamsTabSessionForHost } = await import("@/auth/teams-tab-session");
    await expect(restoreTeamsTabSessionForHost("teams:tab:session-1")).resolves.toBe(authContext);

    expect(fetchAuthContextOnceForSession).toHaveBeenCalledWith("teams:tab:session-1");
    expect(requestTeamsTabSsoToken).not.toHaveBeenCalled();
    expect(bootstrapTeamsTabSession).not.toHaveBeenCalled();
  });

  it("does not reuse a regular web session inside the Teams host", async () => {
    const authContext = buildAuthContext();

    requestTeamsTabSsoToken.mockResolvedValue("teams-sso-token");
    bootstrapTeamsTabSession.mockResolvedValue({
      email: "finance@example.com",
      expires_at: "2026-04-21T12:00:00Z",
      matched_by: "tid_oid",
      session_id: "teams:tab:session-1",
      status: "authenticated",
    });
    fetchAuthContextOnceForSession.mockResolvedValue(authContext);

    const { restoreTeamsTabSessionForHost } = await import("@/auth/teams-tab-session");
    await expect(restoreTeamsTabSessionForHost("web:desktop:old-session")).resolves.toBe(authContext);

    expect(fetchAuthContextOnceForSession).toHaveBeenCalledWith("teams:tab:session-1");
    expect(requestTeamsTabSsoToken).toHaveBeenCalledTimes(1);
    expect(bootstrapTeamsTabSession).toHaveBeenCalledTimes(1);
  });

  it("falls back to Teams SSO when the cached Teams tab session is no longer valid", async () => {
    const { ApiError } = await import("@/lib/api-client");
    const authContext = buildAuthContext();

    fetchAuthContextOnceForSession
      .mockRejectedValueOnce(new ApiError("session not found", 401))
      .mockResolvedValueOnce(authContext);
    requestTeamsTabSsoToken.mockResolvedValue("teams-sso-token");
    bootstrapTeamsTabSession.mockResolvedValue({
      email: "finance@example.com",
      expires_at: "2026-04-21T12:00:00Z",
      matched_by: "tid_oid",
      session_id: "teams:tab:session-2",
      status: "authenticated",
    });

    const { restoreTeamsTabSessionForHost } = await import("@/auth/teams-tab-session");
    await expect(restoreTeamsTabSessionForHost("teams:tab:expired-session")).resolves.toBe(authContext);

    expect(fetchAuthContextOnceForSession).toHaveBeenNthCalledWith(1, "teams:tab:expired-session");
    expect(fetchAuthContextOnceForSession).toHaveBeenNthCalledWith(2, "teams:tab:session-2");
    expect(requestTeamsTabSsoToken).toHaveBeenCalledTimes(1);
    expect(bootstrapTeamsTabSession).toHaveBeenCalledTimes(1);
  });

  it("clears the in-flight restore after failure so a later Teams retry can run", async () => {
    const authContext = buildAuthContext();

    requestTeamsTabSsoToken
      .mockRejectedValueOnce(new Error("interaction_in_progress"))
      .mockResolvedValueOnce("teams-sso-token");
    bootstrapTeamsTabSession.mockResolvedValue({
      email: "finance@example.com",
      expires_at: "2026-04-21T12:00:00Z",
      matched_by: "tid_oid",
      session_id: "teams:tab:session-1",
      status: "authenticated",
    });
    fetchAuthContextOnceForSession.mockResolvedValue(authContext);

    const { restoreTeamsTabSession } = await import("@/auth/teams-tab-session");

    await expect(
      Promise.all([restoreTeamsTabSession(), restoreTeamsTabSession()]),
    ).rejects.toThrow("Teams SSO token request failed: interaction_in_progress");
    await expect(restoreTeamsTabSession()).resolves.toBe(authContext);

    expect(requestTeamsTabSsoToken).toHaveBeenCalledTimes(2);
    expect(bootstrapTeamsTabSession).toHaveBeenCalledTimes(1);
    expect(fetchAuthContextOnceForSession).toHaveBeenCalledTimes(1);
  });

  it("preserves backend ApiError status while adding the Teams restore phase", async () => {
    const { ApiError } = await import("@/lib/api-client");

    requestTeamsTabSsoToken.mockResolvedValue("teams-sso-token");
    bootstrapTeamsTabSession.mockRejectedValue(new ApiError("invalid teams sso token", 401));

    const { restoreTeamsTabSession } = await import("@/auth/teams-tab-session");

    await expect(restoreTeamsTabSession()).rejects.toMatchObject({
      message: "Teams session bootstrap failed: invalid teams sso token",
      status: 401,
    });

    expect(fetchAuthContextOnceForSession).not.toHaveBeenCalled();
  });
});
