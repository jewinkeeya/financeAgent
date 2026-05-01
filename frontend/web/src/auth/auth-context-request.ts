import type { AuthSessionContext } from "@keeya/contracts";

import { fetchAuthContext } from "@/auth/auth-api";

type InFlightAuthContextRequest = {
  promise: Promise<AuthSessionContext>;
  sessionId: string;
};

const inFlightAuthContextRequests = new Map<string, InFlightAuthContextRequest>();

export function fetchAuthContextOnceForSession(sessionId: string) {
  const existingRequest = inFlightAuthContextRequests.get(sessionId);
  if (existingRequest) {
    return existingRequest.promise;
  }

  // React StrictMode 在开发环境会重放 AuthProvider 的 mount effect。
  // 这里按 session 只合并“尚未完成”的恢复请求，避免页面刷新时重复打
  // /auth/context；用 Map 而不是单个全局槽，是为了避免 session 切换期间
  // A/B 两个恢复请求交错时，把旧 session 的 in-flight 状态覆盖掉。
  // 请求完成后立即释放引用，确保登录后手动刷新权限仍会重新拉取。
  const promise = fetchAuthContext().finally(() => {
    if (inFlightAuthContextRequests.get(sessionId)?.promise === promise) {
      inFlightAuthContextRequests.delete(sessionId);
    }
  });

  inFlightAuthContextRequests.set(sessionId, {
    promise,
    sessionId,
  });

  return promise;
}

export function resetAuthContextRequestDeduper() {
  // 退出登录或强制切换身份时，旧 session 的 in-flight 请求已经不再
  // 具有业务意义。这里提供运行时清理入口，避免稍后落回来的旧响应重新污染
  // AuthProvider 状态。
  inFlightAuthContextRequests.clear();
}

export function resetAuthContextRequestDeduperForTests() {
  // 仅供 Vitest 在用例之间清理模块级 in-flight 状态；运行时不应主动调用，
  // 否则会破坏同一页面刷新周期内的请求合并语义。
  resetAuthContextRequestDeduper();
}
