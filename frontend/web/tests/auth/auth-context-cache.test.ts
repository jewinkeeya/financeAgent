import type { AuthSessionContext } from "@keeya/contracts";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  clearCachedTeamsAuthContext,
  readCachedTeamsAuthContext,
  storeCachedTeamsAuthContext,
} from "@/auth/auth-context-cache";

describe("Teams auth context cache", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("restores a matching Teams tab auth context from localStorage", () => {
    const localStorage = createMemoryStorage();
    vi.stubGlobal("window", { localStorage });
    const authContext = buildAuthContext("teams:tab:session-1");

    storeCachedTeamsAuthContext("teams:tab:session-1", authContext, 1000);

    expect(readCachedTeamsAuthContext("teams:tab:session-1", 1000)).toEqual(authContext);
  });

  it("does not restore web sessions inside Teams", () => {
    const localStorage = createMemoryStorage();
    vi.stubGlobal("window", { localStorage });
    const authContext = buildAuthContext("web:desktop:session-1");

    storeCachedTeamsAuthContext("web:desktop:session-1", authContext, 1000);

    expect(readCachedTeamsAuthContext("web:desktop:session-1", 1000)).toBeNull();
  });

  it("drops expired cached auth context", () => {
    const localStorage = createMemoryStorage();
    vi.stubGlobal("window", { localStorage });
    const authContext = buildAuthContext("teams:tab:session-1");

    storeCachedTeamsAuthContext("teams:tab:session-1", authContext, 1000);

    expect(readCachedTeamsAuthContext("teams:tab:session-1", 1000 + 5 * 60 * 1000 + 1)).toBeNull();
  });

  it("clears the cached Teams auth context", () => {
    const localStorage = createMemoryStorage();
    vi.stubGlobal("window", { localStorage });
    const authContext = buildAuthContext("teams:tab:session-1");

    storeCachedTeamsAuthContext("teams:tab:session-1", authContext, 1000);
    clearCachedTeamsAuthContext();

    expect(readCachedTeamsAuthContext("teams:tab:session-1", 1000)).toBeNull();
  });
});

function createMemoryStorage(): Storage {
  const values = new Map<string, string>();
  return {
    clear() {
      values.clear();
    },
    getItem(key: string) {
      return values.get(key) ?? null;
    },
    key(index: number) {
      return Array.from(values.keys())[index] ?? null;
    },
    get length() {
      return values.size;
    },
    removeItem(key: string) {
      values.delete(key);
    },
    setItem(key: string, value: string) {
      values.set(key, value);
    },
  };
}

function buildAuthContext(sessionId: string): AuthSessionContext {
  return {
    actor: {
      id: "user-1",
      is_current_node_actor: null,
      role: "employee",
      type: "user",
    },
    company: {
      id: "company-1",
      name: "Company 1",
    },
    permissions: {
      allowed_actions: ["task.view_self"],
      data_scope: "self_only",
      llm_view_scope: "summary_only",
      masking_policy: "partial_mask",
    },
    session: {
      channel: "team_bot",
      id: {
        channel: "team_bot",
        namespace: "teams",
        opaque_id: "session-1",
        raw: sessionId,
        subject: "tab",
      },
      request_source: "page_action",
      share_scope: null,
    },
    user: {
      email: "member@example.com",
      id: "user-1",
      name: "Member",
    },
  };
}
