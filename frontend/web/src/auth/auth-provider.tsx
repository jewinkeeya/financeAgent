import type { AuthSessionContext } from "@keeya/contracts";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

import { logout } from "@/auth/auth-api";
import {
  clearCachedWebAuthContext,
  clearCachedTeamsAuthContext,
  readCachedWebAuthContext,
  readCachedTeamsAuthContext,
  storeCachedWebAuthContext,
  storeCachedTeamsAuthContext,
} from "@/auth/auth-context-cache";
import { fetchAuthContextOnceForSession, resetAuthContextRequestDeduper } from "@/auth/auth-context-request";
import { restoreTeamsTabSessionForHost } from "@/auth/teams-tab-session";
import { ApiError, clearStoredSessionId, readStoredSessionId } from "@/lib/api-client";
import { isTeamsPersonalTabHostWindow } from "@/lib/teams-host";

type AuthStatus = "authenticated" | "loading" | "unauthenticated";
type TeamsAutoAuthState = "access_denied" | "auth_unavailable" | "idle";

type AuthProviderValue = {
  authContext: AuthSessionContext | null;
  error: string | null;
  refreshAuthContext: () => Promise<AuthSessionContext | null>;
  signOut: () => Promise<void>;
  status: AuthStatus;
  teamsAutoAuthState: TeamsAutoAuthState;
};

type InitialAuthState = {
  authContext: AuthSessionContext | null;
  status: AuthStatus;
};

const AuthContextValue = createContext<AuthProviderValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [initialAuthState] = useState(readInitialAuthState);
  const [authContext, setAuthContext] = useState<AuthSessionContext | null>(
    initialAuthState.authContext,
  );
  const [status, setStatus] = useState<AuthStatus>(initialAuthState.status);
  const [error, setError] = useState<string | null>(null);
  const [teamsAutoAuthState, setTeamsAutoAuthState] = useState<TeamsAutoAuthState>("idle");

  const refreshAuthContext = useCallback(async () => {
    const isTeamsHost =
      typeof window !== "undefined" && isTeamsPersonalTabHostWindow(window);

    if (isTeamsHost) {
      // 中文注释：Teams 顶部 tab 切换可能让宿主重新加载 iframe。若本地已有同一
      // `teams:tab:*` session 的短期 auth context 缓存，就保持 authenticated
      // 让页面先渲染并并行发起业务数据请求；后台仍然执行正式 restore，
      // 一旦后端拒绝会清缓存并转入 Teams 专用失败页。
      setStatus((currentStatus) => currentStatus === "authenticated" ? currentStatus : "loading");

      try {
        // 中文注释：Teams 自动登录的 token 获取、后端 bootstrap 与 context 拉取必须作为
        // 一条可去重的恢复事务执行。否则本地 StrictMode 重放或重复刷新会并发触发多条
        // Teams SDK token 请求，任意一条后返回的失败都可能把已成功恢复的 workspace session
        // 覆盖成 auth_unavailable。
        const nextAuthContext = await restoreTeamsTabSessionForHost(readStoredSessionId());
        setAuthContext(nextAuthContext);
        storeCachedTeamsAuthContext(nextAuthContext.session.id.raw, nextAuthContext);
        setStatus("authenticated");
        setError(null);
        setTeamsAutoAuthState("idle");
        return nextAuthContext;
      } catch (fetchError) {
      if (fetchError instanceof ApiError && fetchError.status === 403) {
          // 中文注释：403 表示 token 已经可信，但无法映射到内部成员；
          // 这正是“外部用户不允许进入”的产品状态，需要交给路由层跳到
          // `/teams/access-denied`，而不是再回退到邮箱登录页。
          clearStoredSessionId();
          clearCachedTeamsAuthContext();
          clearCachedWebAuthContext();
          setAuthContext(null);
          setStatus("unauthenticated");
          setError(fetchError.message);
          setTeamsAutoAuthState("access_denied");
          return null;
        }

        clearStoredSessionId();
        clearCachedTeamsAuthContext();
        clearCachedWebAuthContext();
        setAuthContext(null);
        setStatus("unauthenticated");
        setError(fetchError instanceof Error ? fetchError.message : "Unable to restore session.");
        setTeamsAutoAuthState("auth_unavailable");
        return null;
      }
    }

    const sessionId = readStoredSessionId();
    if (!sessionId) {
      setAuthContext(null);
      setStatus("unauthenticated");
      setError(null);
      setTeamsAutoAuthState("idle");
      clearCachedWebAuthContext();
      return null;
    }

    // 中文注释：如果初始已经命中同 session 的 Web auth 快照，就保持
    // `authenticated` 并并行校验，避免硬刷新时 RouteGuard 重新落回全屏 loading。
    // 只有在没有可用快照时才进入 loading 态。
    setStatus((currentStatus) =>
      currentStatus === "authenticated" ? currentStatus : "loading",
    );

    try {
      // 刷新登录态时以当前 session 为去重边界。这样开发环境 StrictMode 重放
      // mount effect 时不会重复请求，但 session 轮换后也不会误复用旧身份上下文。
      const nextAuthContext = await fetchAuthContextOnceForSession(sessionId);
      setAuthContext(nextAuthContext);
      storeCachedWebAuthContext(sessionId, nextAuthContext);
      setStatus("authenticated");
      setError(null);
      setTeamsAutoAuthState("idle");
      return nextAuthContext;
    } catch (fetchError) {
      if (fetchError instanceof ApiError && (fetchError.status === 401 || fetchError.status === 403)) {
        clearStoredSessionId();
        clearCachedTeamsAuthContext();
        clearCachedWebAuthContext();
      }

      setAuthContext(null);
      setStatus("unauthenticated");
      setError(fetchError instanceof Error ? fetchError.message : "Unable to restore session.");
      setTeamsAutoAuthState("idle");
      return null;
    }
  }, []);

  const signOut = useCallback(async () => {
    try {
      await logout();
    } finally {
      // 退出时既要清理本地 session id，也要丢弃所有仍在飞行中的
      // `/auth/context` 请求；否则旧请求晚到一步时，可能把刚退出的页面重新
      // 回写成 authenticated，造成“看起来没有真正退出”的错觉。
      resetAuthContextRequestDeduper();
      clearCachedTeamsAuthContext();
      clearCachedWebAuthContext();
      setAuthContext(null);
      setStatus("unauthenticated");
      setError(null);
      setTeamsAutoAuthState("idle");
    }
  }, []);

  useEffect(() => {
    void refreshAuthContext();
  }, [refreshAuthContext]);

  const value = useMemo<AuthProviderValue>(
    () => ({
      authContext,
      error,
      refreshAuthContext,
      signOut,
      status,
      teamsAutoAuthState,
    }),
    [authContext, error, refreshAuthContext, signOut, status, teamsAutoAuthState],
  );

  return <AuthContextValue.Provider value={value}>{children}</AuthContextValue.Provider>;
}

function readInitialAuthState(): InitialAuthState {
  const isTeamsHost =
    typeof window !== "undefined" && isTeamsPersonalTabHostWindow(window);
  if (!isTeamsHost) {
    const sessionId = readStoredSessionId();
    if (!sessionId) {
      return { authContext: null, status: "unauthenticated" };
    }
    // 中文注释：Web 端硬刷新时先尝试读取同 session 的短期缓存快照。
    // 命中后先放行 route guard 与页面数据请求，再并行做一次正式 `/auth/context` 校验；
    // 一旦后端拒绝，refreshAuthContext 会立即清理缓存并退回未登录态。
    const cachedWebAuthContext = readCachedWebAuthContext(sessionId);
    if (cachedWebAuthContext) {
      return { authContext: cachedWebAuthContext, status: "authenticated" };
    }
    return { authContext: null, status: "loading" };
  }

  // 中文注释：这个初始读取只用于 Teams iframe 重启时消除空白期。
  // 缓存必须和当前 localStorage 里的 `teams:tab:*` session 完全匹配；真正权限仍由
  // 随后的 `/auth/context` 后台恢复结果覆盖，不能把缓存当作服务端真相。
  const cachedAuthContext = readCachedTeamsAuthContext(readStoredSessionId());
  if (cachedAuthContext) {
    return { authContext: cachedAuthContext, status: "authenticated" };
  }

  return { authContext: null, status: "loading" };
}

export function useAuth() {
  const context = useContext(AuthContextValue);

  if (!context) {
    throw new Error("useAuth must be used within AuthProvider");
  }

  return context;
}
