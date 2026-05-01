import type { AuthSessionContext } from "@keeya/contracts";

const TEAMS_AUTH_CONTEXT_CACHE_KEY = "keeya_teams_auth_context_cache_v1";
const TEAMS_AUTH_CONTEXT_CACHE_TTL_MS = 5 * 60 * 1000;
const WEB_AUTH_CONTEXT_CACHE_KEY = "keeya_web_auth_context_cache_v1";
const WEB_AUTH_CONTEXT_CACHE_TTL_MS = 5 * 60 * 1000;

type CachedTeamsAuthContext = {
  cachedAt: number;
  context: AuthSessionContext;
  sessionId: string;
};
type CachedWebAuthContext = {
  cachedAt: number;
  context: AuthSessionContext;
  sessionId: string;
};

export function readCachedTeamsAuthContext(
  sessionId: string | null,
  now = Date.now(),
): AuthSessionContext | null {
  if (!isTeamsTabSessionId(sessionId) || typeof window === "undefined") {
    return null;
  }

  try {
    const rawPayload = window.localStorage.getItem(TEAMS_AUTH_CONTEXT_CACHE_KEY);
    if (!rawPayload) {
      return null;
    }

    const payload = JSON.parse(rawPayload) as Partial<CachedTeamsAuthContext>;
    if (
      payload.sessionId !== sessionId ||
      payload.context?.session.id.raw !== sessionId ||
      typeof payload.cachedAt !== "number"
    ) {
      return null;
    }
    if (now - payload.cachedAt > TEAMS_AUTH_CONTEXT_CACHE_TTL_MS) {
      return null;
    }

    return payload.context;
  } catch {
    return null;
  }
}

export function storeCachedTeamsAuthContext(
  sessionId: string,
  context: AuthSessionContext,
  now = Date.now(),
) {
  if (
    !isTeamsTabSessionId(sessionId) ||
    context.session.id.raw !== sessionId ||
    typeof window === "undefined"
  ) {
    return;
  }

  try {
    // 中文注释：Teams 顶部 tab 切换会重新加载 iframe，模块级内存会丢失；
    // 这里把最小 auth context 快照放到 localStorage，只用于下一次 iframe 启动时
    // 先通过前端 route guard 并启动页面数据请求。后端 API 仍然依赖
    // `X-Keeya-Session-Id` 做最终鉴权，后台 `/auth/context` 校验失败时会清掉该缓存。
    window.localStorage.setItem(
      TEAMS_AUTH_CONTEXT_CACHE_KEY,
      JSON.stringify({
        cachedAt: now,
        context,
        sessionId,
      } satisfies CachedTeamsAuthContext),
    );
  } catch {
    return;
  }
}

export function clearCachedTeamsAuthContext() {
  if (typeof window === "undefined") {
    return;
  }

  try {
    window.localStorage.removeItem(TEAMS_AUTH_CONTEXT_CACHE_KEY);
  } catch {
    return;
  }
}

export function readCachedWebAuthContext(
  sessionId: string | null,
  now = Date.now(),
): AuthSessionContext | null {
  if (!isWebSessionId(sessionId) || typeof window === "undefined") {
    return null;
  }

  try {
    const rawPayload = window.localStorage.getItem(WEB_AUTH_CONTEXT_CACHE_KEY);
    if (!rawPayload) {
      return null;
    }
    const payload = JSON.parse(rawPayload) as Partial<CachedWebAuthContext>;
    if (
      payload.sessionId !== sessionId ||
      payload.context?.session.id.raw !== sessionId ||
      typeof payload.cachedAt !== "number"
    ) {
      return null;
    }
    if (now - payload.cachedAt > WEB_AUTH_CONTEXT_CACHE_TTL_MS) {
      return null;
    }
    return payload.context;
  } catch {
    return null;
  }
}

export function storeCachedWebAuthContext(
  sessionId: string,
  context: AuthSessionContext,
  now = Date.now(),
) {
  if (
    !isWebSessionId(sessionId) ||
    context.session.id.raw !== sessionId ||
    typeof window === "undefined"
  ) {
    return;
  }

  try {
    // 中文注释：Web 端硬刷新时，RouteGuard 默认会先等待 `/auth/context` 返回，
    // 首屏会被固定阻塞约 400~700ms。这里把同 session 的 auth context
    // 短时缓存到 localStorage，只用于刷新后的“先渲染、后校验”：
    // 1. 页面可立即通过 guard 并发起业务请求；
    // 2. 后台仍会马上请求 `/auth/context` 做正式校验；
    // 3. 校验失败时 AuthProvider 会清缓存并回到未登录态。
    window.localStorage.setItem(
      WEB_AUTH_CONTEXT_CACHE_KEY,
      JSON.stringify({
        cachedAt: now,
        context,
        sessionId,
      } satisfies CachedWebAuthContext),
    );
  } catch {
    return;
  }
}

export function clearCachedWebAuthContext() {
  if (typeof window === "undefined") {
    return;
  }

  try {
    window.localStorage.removeItem(WEB_AUTH_CONTEXT_CACHE_KEY);
  } catch {
    return;
  }
}

function isTeamsTabSessionId(sessionId: string | null): sessionId is string {
  return typeof sessionId === "string" && sessionId.startsWith("teams:tab:");
}

function isWebSessionId(sessionId: string | null): sessionId is string {
  return typeof sessionId === "string" && sessionId.startsWith("web:");
}
