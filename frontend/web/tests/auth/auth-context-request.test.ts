import type { AuthSessionContext } from "@keeya/contracts";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  fetchAuthContextOnceForSession,
  resetAuthContextRequestDeduper,
  resetAuthContextRequestDeduperForTests,
} from "@/auth/auth-context-request";
import { fetchAuthContext } from "@/auth/auth-api";

vi.mock("@/auth/auth-api", () => ({
  fetchAuthContext: vi.fn(),
}));

const mockedFetchAuthContext = vi.mocked(fetchAuthContext);

describe("auth context request deduper", () => {
  afterEach(() => {
    resetAuthContextRequestDeduperForTests();
    mockedFetchAuthContext.mockReset();
  });

  it("shares one in-flight auth context request for the same session", async () => {
    const deferred = createDeferred<AuthSessionContext>();
    const authContext = buildAuthContext("session-a");
    mockedFetchAuthContext.mockReturnValueOnce(deferred.promise);

    const firstRequest = fetchAuthContextOnceForSession("session-a");
    const replayedRequest = fetchAuthContextOnceForSession("session-a");

    // 这个断言守住刷新页面时的用户可见体验：React StrictMode 会重放
    // AuthProvider 的恢复 effect，但同一 session 的恢复请求不能因此打两次网络。
    expect(replayedRequest).toBe(firstRequest);
    expect(mockedFetchAuthContext).toHaveBeenCalledTimes(1);

    deferred.resolve(authContext);

    await expect(firstRequest).resolves.toBe(authContext);
    await expect(replayedRequest).resolves.toBe(authContext);
  });

  it("starts a separate request when the session id changes", () => {
    mockedFetchAuthContext
      .mockReturnValueOnce(createDeferred<AuthSessionContext>().promise)
      .mockReturnValueOnce(createDeferred<AuthSessionContext>().promise);

    const firstRequest = fetchAuthContextOnceForSession("session-a");
    const secondSessionRequest = fetchAuthContextOnceForSession("session-b");

    // 不同 session 代表不同登录态边界，不能为了去重把旧身份上下文复用到新登录态。
    expect(secondSessionRequest).not.toBe(firstRequest);
    expect(mockedFetchAuthContext).toHaveBeenCalledTimes(2);
  });

  it("keeps deduping the original session while another session is also in flight", () => {
    mockedFetchAuthContext
      .mockReturnValueOnce(createDeferred<AuthSessionContext>().promise)
      .mockReturnValueOnce(createDeferred<AuthSessionContext>().promise);

    const firstSessionRequest = fetchAuthContextOnceForSession("session-a");
    const secondSessionRequest = fetchAuthContextOnceForSession("session-b");
    const replayedFirstSessionRequest = fetchAuthContextOnceForSession("session-a");

    // session 切换期间可能短暂同时存在多个恢复请求；去重必须按 session 维度记录，
    // 不能只保留最近一次请求，否则旧 session 的 StrictMode replay 仍可能重复打网络。
    expect(replayedFirstSessionRequest).toBe(firstSessionRequest);
    expect(secondSessionRequest).not.toBe(firstSessionRequest);
    expect(mockedFetchAuthContext).toHaveBeenCalledTimes(2);
  });

  it("allows a fresh request after the previous request settles", async () => {
    const firstContext = buildAuthContext("session-a");
    const secondContext = buildAuthContext("session-a");
    mockedFetchAuthContext
      .mockResolvedValueOnce(firstContext)
      .mockResolvedValueOnce(secondContext);

    await expect(fetchAuthContextOnceForSession("session-a")).resolves.toBe(firstContext);
    await expect(fetchAuthContextOnceForSession("session-a")).resolves.toBe(secondContext);

    // 去重只覆盖 in-flight 请求，不做长期缓存；登录后手动 refresh 仍要能拿到新权限。
    expect(mockedFetchAuthContext).toHaveBeenCalledTimes(2);
  });

  it("drops all in-flight requests when logout clears the auth runtime", () => {
    mockedFetchAuthContext.mockReturnValue(createDeferred<AuthSessionContext>().promise);

    const firstRequest = fetchAuthContextOnceForSession("session-a");
    resetAuthContextRequestDeduper();
    const replayedAfterReset = fetchAuthContextOnceForSession("session-a");

    // 用户点击退出后，旧 session 的恢复请求不应继续参与去重；
    // 新的认证流程必须从干净状态重新发起请求。
    expect(replayedAfterReset).not.toBe(firstRequest);
    expect(mockedFetchAuthContext).toHaveBeenCalledTimes(2);
  });
});

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });

  return { promise, reject, resolve };
}

function buildAuthContext(sessionId: string): AuthSessionContext {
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
      allowed_actions: ["task.view_self"],
      data_scope: "company_all",
      llm_view_scope: "authorized_detail",
      masking_policy: "none",
    },
    session: {
      channel: "desktop",
      id: {
        channel: "desktop",
        namespace: "session",
        opaque_id: sessionId,
        raw: sessionId,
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
