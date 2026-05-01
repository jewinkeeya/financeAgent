import { afterEach, describe, expect, it, vi } from "vitest";

import {
  TEAMS_ENTITY_ID_QUERY_PARAM,
  TEAMS_HOST_QUERY_FLAG,
  TEAMS_LOCALE_QUERY_PARAM,
  TEAMS_LOGIN_HINT_QUERY_PARAM,
  TEAMS_THEME_QUERY_PARAM,
  applyTeamsThemeToDocument,
  createBrowserTeamsHostContext,
  mergeTeamsHostContext,
  readTeamsHostBootstrap,
} from "../../src/lib/teams-host";

describe("teams host helpers", () => {
  afterEach(() => {
    vi.resetModules();
    vi.doUnmock("@microsoft/teams-js");
  });

  it("reads bootstrap hints from the manifest query placeholders", () => {
    const params = new URLSearchParams({
      [TEAMS_HOST_QUERY_FLAG]: "1",
      [TEAMS_THEME_QUERY_PARAM]: "dark",
      [TEAMS_LOCALE_QUERY_PARAM]: "fr-FR",
      [TEAMS_ENTITY_ID_QUERY_PARAM]: "keeya-my-tasks",
      [TEAMS_LOGIN_HINT_QUERY_PARAM]: "member@keeya.example.com",
    });

    expect(readTeamsHostBootstrap(params)).toEqual({
      entityId: "keeya-my-tasks",
      isTeamsHostHint: true,
      locale: "fr-FR",
      loginHint: "member@keeya.example.com",
      theme: "dark",
    });
  });

  it("keeps a stable browser fallback before the SDK is available", () => {
    const bootstrap = readTeamsHostBootstrap(
      new URLSearchParams({
        [TEAMS_HOST_QUERY_FLAG]: "1",
      }),
    );

    expect(createBrowserTeamsHostContext(bootstrap)).toEqual({
      entityId: null,
      frameContext: null,
      hostClientType: null,
      isTeamsHostHint: true,
      locale: null,
      loginHint: null,
      status: "bootstrap_only",
      theme: "default",
    });
  });

  it("prefers SDK values when Teams runtime returns richer context", () => {
    const bootstrap = readTeamsHostBootstrap(
      new URLSearchParams({
        [TEAMS_HOST_QUERY_FLAG]: "1",
        [TEAMS_LOCALE_QUERY_PARAM]: "en-US",
      }),
    );

    expect(
      mergeTeamsHostContext(bootstrap, {
        app: {
          host: { clientType: "teams" },
          locale: "fr-FR",
          theme: "contrast",
        },
        page: {
          frameContext: "content",
          id: "keeya-my-tasks",
        },
        user: {
          loginHint: "owner@keeya.example.com",
        },
      }),
    ).toEqual({
      entityId: "keeya-my-tasks",
      frameContext: "content",
      hostClientType: "teams",
      isTeamsHostHint: true,
      locale: "fr-FR",
      loginHint: "owner@keeya.example.com",
      status: "sdk_ready",
      theme: "contrast",
    });
  });

  it("writes the normalized Teams theme to the document dataset", () => {
    const documentRef = {
      documentElement: {
        dataset: {} as Record<string, string>,
      },
    } as Document;

    applyTeamsThemeToDocument("dark", documentRef);

    expect(documentRef.documentElement.dataset.teamsTheme).toBe("dark");
  });

  it("treats Teams routes as Teams-hosted before relying on manifest query hints", async () => {
    const { isTeamsPersonalTabHostWindow } = await import("../../src/lib/teams-host");

    expect(
      isTeamsPersonalTabHostWindow({
        location: {
          pathname: "/teams/tasks",
          search: "",
        },
      } as Window),
    ).toBe(true);
    expect(
      isTeamsPersonalTabHostWindow({
        location: {
          pathname: "/app/dashboard",
          search: "?teams_host=1",
        },
      } as Window),
    ).toBe(false);
  });

  it("falls back to an interactive Teams SSO prompt after silent token acquisition fails", async () => {
    const getAuthToken = vi
      .fn()
      .mockRejectedValueOnce(new Error("consent_required"))
      .mockResolvedValueOnce("teams-tab-token");
    const initialize = vi.fn().mockResolvedValue(undefined);

    vi.doMock("@microsoft/teams-js", () => ({
      app: {
        initialize,
      },
      authentication: {
        getAuthToken,
      },
    }));

    const { requestTeamsTabSsoToken } = await import("../../src/lib/teams-host");

    await expect(requestTeamsTabSsoToken()).resolves.toBe("teams-tab-token");
    expect(initialize).toHaveBeenCalledTimes(1);
    expect(getAuthToken).toHaveBeenNthCalledWith(1, {
      silent: true,
    });
    expect(getAuthToken).toHaveBeenNthCalledWith(2, {
      silent: false,
    });
  });
});
