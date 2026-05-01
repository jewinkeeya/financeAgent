import type { AllowedAction, AuthSessionContext } from "@keeya/contracts";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  buildPersonalAccountView,
  canManageCompanySettings,
  loadCompanySettingsPageData,
} from "../../src/lib/company-settings-page-data";

describe("company settings page data loader", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("only fetches company profile for authenticated users without team.manage", async () => {
    const fetchCompanyProfile = vi.fn().mockResolvedValue(buildCompanyProfile());
    const fetchTeamSettings = vi.fn().mockResolvedValue({ members: [] });

    const result = await loadCompanySettingsPageData({
      authContext: buildAuthContext([]),
      fetchCompanyProfile,
      fetchTeamSettings,
    });

    expect(result.hasManagementAccess).toBe(false);
    expect(result.companyProfile).toEqual(buildCompanyProfile());
    expect(result.teamSettings).toBeNull();
    expect(result.teamError).toBeNull();
    expect(fetchCompanyProfile).toHaveBeenCalledTimes(1);
    expect(fetchTeamSettings).not.toHaveBeenCalled();
  });

  it("fetches both company profile and team settings for team managers", async () => {
    const fetchCompanyProfile = vi.fn().mockResolvedValue(buildCompanyProfile());
    const fetchTeamSettings = vi.fn().mockResolvedValue({ members: [{ id: "member-1" }] });

    const result = await loadCompanySettingsPageData({
      authContext: buildAuthContext(["team.manage"]),
      fetchCompanyProfile,
      fetchTeamSettings,
    });

    expect(result.hasManagementAccess).toBe(true);
    expect(result.teamSettings).toEqual({ members: [{ id: "member-1" }] });
    expect(result.teamError).toBeNull();
    expect(fetchCompanyProfile).toHaveBeenCalledTimes(1);
    expect(fetchTeamSettings).toHaveBeenCalledTimes(1);
  });

  it("keeps company profile visible when team settings fail for managers", async () => {
    const fetchCompanyProfile = vi.fn().mockResolvedValue(buildCompanyProfile());
    const fetchTeamSettings = vi.fn().mockRejectedValue(new Error("Unable to load team settings."));

    const result = await loadCompanySettingsPageData({
      authContext: buildAuthContext(["team.manage"]),
      fetchCompanyProfile,
      fetchTeamSettings,
    });

    expect(result.hasManagementAccess).toBe(true);
    expect(result.companyProfile).toEqual(buildCompanyProfile());
    expect(result.teamSettings).toBeNull();
    expect(result.teamError).toBe("Unable to load team settings.");
  });

  it("builds the personal account card from the global auth context", () => {
    expect(buildPersonalAccountView(buildAuthContext(["team.manage"]), "en-US")).toEqual({
      email: "user-1@example.com",
      name: "User 1",
      role: "Company owner",
    });
  });

  it("treats team.manage as the company settings management gate", () => {
    expect(canManageCompanySettings(buildAuthContext(["team.manage"]))).toBe(true);
    expect(canManageCompanySettings(buildAuthContext(["task.view_self"]))).toBe(false);
    expect(canManageCompanySettings(null)).toBe(false);
  });
});

function buildAuthContext(allowedActions: AllowedAction[]): AuthSessionContext {
  return {
    actor: {
      id: "user-1",
      is_current_node_actor: null,
      role: "owner",
      type: "user",
    },
    company: {
      id: "company-1",
      name: "Company 1",
    },
    permissions: {
      allowed_actions: allowedActions,
      data_scope: "company_all",
      llm_view_scope: "authorized_detail",
      masking_policy: "none",
    },
    session: {
      channel: "desktop",
      id: {
        channel: "desktop",
        namespace: "session",
        opaque_id: "session-1",
        raw: "session-1",
        subject: "user-1",
      },
      request_source: "page_action",
      share_scope: null,
    },
    user: {
      email: "user-1@example.com",
      id: "user-1",
      name: "User 1",
    },
  };
}

function buildCompanyProfile() {
  return {
    activation_invite_code: "AB12CD34",
    company_id: "company-1",
    company_name: "Demo Company",
    company_scale_code: "10_50" as const,
    consent_agreed_at: null,
    default_locale: "en-US" as const,
    main_business_code: "651",
    updated_at: null,
  };
}
