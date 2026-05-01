import { buildFinanceApiUrl, resolveFinanceApiBaseUrl } from "@/lib/finance-api-gateway";
import { LOCALE_REQUEST_HEADER_NAME } from "@/i18n/locales";
import { readStoredLocalePreference } from "@/i18n/locale-preference";

export const WEB_SESSION_STORAGE_KEY = "keeya_session_id";
const WEB_SESSION_COOKIE_NAME = "keeya_session_id";
const WEB_SESSION_COOKIE_MAX_AGE_SECONDS = 60 * 60 * 24;

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

type JsonRequestInit = Omit<RequestInit, "body"> & {
  body?: unknown;
};

type BlobRequestInit = Omit<RequestInit, "body">;

export function buildApiUrl(path: string) {
  // URL 拼装不再在这里手写路径白名单和字符串拼接，
  // 而是统一委托给共享 gateway 模块，并把 env 解析保持为内部细节。
  // 这样业务层只依赖 `buildApiUrl` / `requestJson` 这类公开行为，不会额外暴露
  // 一个只为测试服务的 base-url helper。
  return buildFinanceApiUrl(
    path,
    resolveFinanceApiBaseUrl(
      import.meta.env.VITE_KEEYA_API_BASE_URL,
      import.meta.env.VITE_KEEYA_API_GATEWAY_PREFIX,
    ),
  );
}

export function readStoredSessionId() {
  if (typeof window === "undefined" && typeof document === "undefined") {
    return null;
  }

  const sessionIdFromStorage =
    typeof window === "undefined" ? null : window.localStorage.getItem(WEB_SESSION_STORAGE_KEY);
  if (sessionIdFromStorage && sessionIdFromStorage.trim()) {
    return sessionIdFromStorage;
  }

  const sessionIdFromCookie = readSessionIdFromCookie();
  if (sessionIdFromCookie && typeof window !== "undefined") {
    // 中文注释：重启后如果 localStorage 丢了，但 cookie 仍在有效期内，
    // 这里会把 cookie 里的 session 回填到 localStorage，让后续所有请求继续沿用
    // 统一的 `X-Keeya-Session-Id` 注入路径，避免调用方分叉读取来源。
    window.localStorage.setItem(WEB_SESSION_STORAGE_KEY, sessionIdFromCookie);
  }
  return sessionIdFromCookie;
}

export function storeSessionId(sessionId: string) {
  if (typeof window !== "undefined") {
    window.localStorage.setItem(WEB_SESSION_STORAGE_KEY, sessionId);
  }

  if (typeof document !== "undefined") {
    // 中文注释：session 继续写 localStorage，同时额外写一份 24 小时 cookie。
    // localStorage 在同域不同端口之间不共享，cookie 可以跨端口复用；
    // 这能覆盖 Vite 端口变化、桌面壳重启等场景下“重启即掉登录态”的体验问题。
    document.cookie = buildSessionCookie(sessionId);
  }
}

export function clearStoredSessionId() {
  if (typeof window !== "undefined") {
    window.localStorage.removeItem(WEB_SESSION_STORAGE_KEY);
  }

  if (typeof document !== "undefined") {
    document.cookie = buildExpiredSessionCookie();
  }
}

export async function requestJson<T>(path: string, init?: JsonRequestInit) {
  const { body, ...requestInitWithoutBody } = init ?? {};
  const requestInit = buildAuthenticatedApiRequestInit(requestInitWithoutBody);
  const headers = requestInit.headers;

  if (body !== undefined) {
    if (!headers.has("content-type")) {
      headers.set("content-type", "application/json");
    }
    requestInit.body = JSON.stringify(body);
  }

  const response = await fetch(buildApiUrl(path), requestInit);

  if (!response.ok) {
    throw new ApiError(await getResponseErrorMessage(response), response.status);
  }

  return (await response.json()) as T;
}

export async function requestBlob(url: string, init?: BlobRequestInit) {
  const response = await fetch(url, buildAuthenticatedApiRequestInit(init));

  if (!response.ok) {
    throw new ApiError(await getResponseErrorMessage(response), response.status);
  }

  return response.blob();
}

function buildAuthenticatedApiRequestInit(init?: RequestInit) {
  const headers = new Headers(init?.headers);
  const requestInit: RequestInit & { headers: Headers } = {
    ...init,
    credentials: init?.credentials ?? "include",
    headers,
  };

  const sessionId = readStoredSessionId();
  if (sessionId && !headers.has("X-Keeya-Session-Id")) {
    headers.set("X-Keeya-Session-Id", sessionId);
  }

  const locale = readStoredLocalePreference();
  if (!headers.has(LOCALE_REQUEST_HEADER_NAME)) {
    // 业务 API 与受保护文件下载都从同一处补 session/locale。
    // 浏览器直接加载 img/iframe 时无法设置自定义 header，因此需要由页面
    // 先 fetch 成 blob，再把本地 blob URL 交给预览节点渲染。
    headers.set(LOCALE_REQUEST_HEADER_NAME, locale);
  }

  return requestInit;
}

async function getResponseErrorMessage(response: Response) {
  const contentType = response.headers.get("content-type") ?? "";
  const text = await response.text();

  if (contentType.includes("application/json")) {
    try {
      const payload = JSON.parse(text) as {
        detail?: string | Record<string, unknown>;
        message?: string;
      };
      if (typeof payload.detail === "string") {
        return payload.detail;
      }
      if (payload.detail && typeof payload.detail === "object") {
        return formatStructuredErrorDetail(payload.detail, response.status, payload.message);
      }
      return payload.message ?? `Request failed with ${response.status}`;
    } catch {
      return text || `Request failed with ${response.status}`;
    }
  }

  return text || `Request failed with ${response.status}`;
}

function formatStructuredErrorDetail(
  detail: Record<string, unknown>,
  status: number,
  fallbackMessage?: string,
) {
  // 权限失败等接口会返回结构化 detail 对象。
  // 这里把 current_role / required_roles / required_actions 拼成稳定文案，
  // 让页面直接显示“当前角色缺什么权限”，避免只能看到 [object Object]。
  const message = readNonEmptyString(detail.message) ?? fallbackMessage ?? `Request failed with ${status}`;
  const reasonCode = readNonEmptyString(detail.reason_code);
  const currentRole = readNonEmptyString(detail.current_role);
  const requiredRole = readNonEmptyString(detail.required_role);
  const requiredRoles = [
    ...readStringList(detail.required_roles),
    ...(requiredRole ? [requiredRole] : []),
  ];
  const requiredAnyActions = [
    ...readStringList(detail.required_any_actions),
    ...readStringList(detail.required_actions),
  ];
  const requiredAllActions = readStringList(detail.required_all_actions);
  const supplements: string[] = [];

  if (currentRole) {
    supplements.push(`current role: ${currentRole}`);
  }
  if (requiredRoles.length > 0) {
    supplements.push(`required role: ${dedupe(requiredRoles).join(" / ")}`);
  }
  if (requiredAnyActions.length > 0) {
    supplements.push(`required action (any): ${dedupe(requiredAnyActions).join(", ")}`);
  }
  if (requiredAllActions.length > 0) {
    supplements.push(`required action (all): ${dedupe(requiredAllActions).join(", ")}`);
  }
  if (reasonCode) {
    supplements.push(`reason_code: ${reasonCode}`);
  }
  if (supplements.length === 0) {
    return message;
  }
  return `${message} (${supplements.join("; ")})`;
}

function readNonEmptyString(value: unknown) {
  if (typeof value !== "string") {
    return null;
  }
  const normalized = value.trim();
  return normalized ? normalized : null;
}

function readStringList(value: unknown) {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.flatMap((item) => {
    const normalized = readNonEmptyString(item);
    return normalized ? [normalized] : [];
  });
}

function dedupe(values: string[]) {
  return [...new Set(values)];
}

function buildSessionCookie(sessionId: string) {
  return `${WEB_SESSION_COOKIE_NAME}=${encodeURIComponent(sessionId)}; path=/; max-age=${WEB_SESSION_COOKIE_MAX_AGE_SECONDS}; samesite=lax`;
}

function buildExpiredSessionCookie() {
  return `${WEB_SESSION_COOKIE_NAME}=; path=/; max-age=0; samesite=lax`;
}

function readSessionIdFromCookie() {
  if (typeof document === "undefined") {
    return null;
  }

  const cookieValue = document.cookie
    .split(/;\s*/)
    .find((pair) => pair.startsWith(`${WEB_SESSION_COOKIE_NAME}=`))
    ?.split("=")[1];

  if (!cookieValue) {
    return null;
  }

  try {
    const normalizedSessionId = decodeURIComponent(cookieValue).trim();
    return normalizedSessionId || null;
  } catch {
    return null;
  }
}
