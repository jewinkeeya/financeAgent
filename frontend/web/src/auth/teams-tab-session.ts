import type { AuthSessionContext } from "@keeya/contracts";

import { bootstrapTeamsTabSession } from "@/auth/auth-api";
import { fetchAuthContextOnceForSession } from "@/auth/auth-context-request";
import { ApiError, clearStoredSessionId } from "@/lib/api-client";
import { requestTeamsTabSsoToken } from "@/lib/teams-host";

let inFlightTeamsTabSessionRestore: Promise<AuthSessionContext> | null = null;

export async function restoreTeamsTabSessionForHost(storedSessionId: string | null) {
  if (isStoredTeamsTabSessionId(storedSessionId)) {
    try {
      // 中文注释：Tasks / Settings 是同一个 Teams Personal App 里的不同 tab。
      // 用户已经在 Tasks 完成过 SSO bootstrap 后，本地保存的是 `teams:tab:*`
      // session；切到 Settings 时先用这个 session 恢复 AuthContext，避免每个 tab
      // 都重新走一遍 Teams SDK token 与后端 bootstrap 网络链路。
      return await fetchAuthContextOnceForSession(storedSessionId);
    } catch (error) {
      if (!isRecoverableStoredTeamsSessionError(error)) {
        throw buildTeamsRestorePhaseError("Teams cached session restore failed", error);
      }

      // 中文注释：只有旧 Teams tab session 已过期、被撤销或身份恢复失败时，才清理
      // 本地 session 并回到 SSO bootstrap。普通 `web:desktop:*` session 从不在这里复用，
      // 防止浏览器工作台残留身份被 Teams tab 误信。
      clearStoredSessionId();
    }
  }

  return restoreTeamsTabSession();
}

export function restoreTeamsTabSession() {
  if (!inFlightTeamsTabSessionRestore) {
    // 中文注释：Teams Personal Tab 的自动登录是一整条恢复链路，而不是三个彼此独立的请求：
    // 1. 从 Teams SDK 取得当前宿主签发的 SSO token；
    // 2. 交给后端校验 token 并签发 Keeya session；
    // 3. 用新 session 拉取正式 workspace AuthContext。
    // React StrictMode、本地刷新或多个调用方可能在同一轮页面启动里重复触发这条链路。
    // 如果不在源头合并，同一用户会同时打出多次 getAuthToken/bootstrap/context；
    // 后完成的失败请求可能覆盖先完成的成功请求，把已恢复的 Teams tab 又推到
    // `/teams/auth-unavailable`。这里用模块级 in-flight promise 把“同一时刻的恢复”
    // 收敛成一次，失败后再清空，保留用户重新打开 tab 或手动刷新后的重试能力。
    inFlightTeamsTabSessionRestore = restoreTeamsTabSessionOnce().finally(() => {
      inFlightTeamsTabSessionRestore = null;
    });
  }

  return inFlightTeamsTabSessionRestore;
}

export function resetTeamsTabSessionRestoreForTests() {
  inFlightTeamsTabSessionRestore = null;
}

async function restoreTeamsTabSessionOnce() {
  let ssoToken: string;
  try {
    ssoToken = await requestTeamsTabSsoToken();
  } catch (error) {
    throw buildTeamsRestorePhaseError("Teams SSO token request failed", error);
  }

  let sessionPayload: Awaited<ReturnType<typeof bootstrapTeamsTabSession>>;
  try {
    sessionPayload = await bootstrapTeamsTabSession({
      ssoToken,
    });
  } catch (error) {
    throw buildTeamsRestorePhaseError("Teams session bootstrap failed", error);
  }

  try {
    return await fetchAuthContextOnceForSession(sessionPayload.session_id);
  } catch (error) {
    throw buildTeamsRestorePhaseError("Teams auth context restore failed", error);
  }
}

function buildTeamsRestorePhaseError(phase: string, error: unknown) {
  // 中文注释：auth-unavailable 页面以前只显示一条通用文案，导致 Teams SDK、
  // bootstrap 验签和后续 AuthContext 恢复三个阶段完全不可区分。这里保留原始
  // ApiError 的 HTTP status，让 AuthProvider 仍能把 403 映射到 access-denied；
  // 同时把失败阶段拼进 message，方便热启动调试时直接在 Teams tab 页面看到断点。
  if (error instanceof ApiError) {
    return new ApiError(`${phase}: ${error.message}`, error.status);
  }
  if (error instanceof Error) {
    return new Error(`${phase}: ${error.message}`);
  }
  return new Error(`${phase}: unknown error`);
}

function isStoredTeamsTabSessionId(sessionId: string | null): sessionId is string {
  return typeof sessionId === "string" && sessionId.startsWith("teams:tab:");
}

function isRecoverableStoredTeamsSessionError(error: unknown) {
  return error instanceof ApiError && (error.status === 401 || error.status === 403);
}
