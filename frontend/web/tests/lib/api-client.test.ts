import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  buildApiUrl,
  clearStoredSessionId,
  readStoredSessionId,
  requestBlob,
  requestJson,
  storeSessionId,
} from "../../src/lib/api-client";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

describe("api client", () => {
  const originalWindow = globalThis.window;
  const originalDocument = globalThis.document;
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    let cookieValue = "";
    const storage = new Map<string, string>();

    Object.defineProperty(globalThis, "window", {
      configurable: true,
      value: {
        localStorage: {
          getItem(key: string) {
            return storage.get(key) ?? null;
          },
          removeItem(key: string) {
            storage.delete(key);
          },
          setItem(key: string, value: string) {
            storage.set(key, value);
          },
        },
      },
    });

    Object.defineProperty(globalThis, "document", {
      configurable: true,
      value: {
        get cookie() {
          return cookieValue;
        },
        set cookie(value: string) {
          cookieValue = value;
        },
      },
    });
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    vi.restoreAllMocks();

    if (originalFetch === undefined) {
      Reflect.deleteProperty(globalThis, "fetch");
    } else {
      Object.defineProperty(globalThis, "fetch", {
        configurable: true,
        value: originalFetch,
      });
    }

    if (originalWindow === undefined) {
      Reflect.deleteProperty(globalThis, "window");
    } else {
      Object.defineProperty(globalThis, "window", {
        configurable: true,
        value: originalWindow,
      });
    }

    if (originalDocument === undefined) {
      Reflect.deleteProperty(globalThis, "document");
    } else {
      Object.defineProperty(globalThis, "document", {
        configurable: true,
        value: originalDocument,
      });
    }
  });

  it("keeps base-url resolution internal instead of exporting a test-only helper", () => {
    // 这里直接守护 API client 的公开边界。
    // 业务代码真正需要的是 `buildApiUrl` / `requestJson`，不是单独拿到一个
    // “解析 base url” 的 helper；如果继续把它 export 出去，就会变成只为测试存在的接口。
    const source = readFileSync(`${projectRoot}src/lib/api-client.ts`, "utf8");

    expect(source).not.toContain("export function getApiBaseUrl");
  });

  it("defaults relative browser API requests to the finance-api gateway prefix", () => {
    // 这条断言守护新的浏览器侧约定。
    // 当部署环境没有显式注入独立后端域名时，前端必须统一走 env 指定的 gateway 前缀，
    // 再由 Vite/Nginx 去掉前缀并转发到 FastAPI 的真实根路径。
    // `copilotkit` 也属于同一个后端进程，所以不能保留额外的裸路径特例。
    vi.stubEnv("VITE_KEEYA_API_BASE_URL", "");
    vi.stubEnv("VITE_KEEYA_API_GATEWAY_PREFIX", "/finance-api");

    expect(buildApiUrl("/auth/context")).toBe("/finance-api/auth/context");
    expect(buildApiUrl("company/profile")).toBe("/finance-api/company/profile");
    expect(buildApiUrl("/copilotkit/info")).toBe("/finance-api/copilotkit/info");
  });

  it("still honors an explicit API base url override and trims trailing slashes", () => {
    // 保留显式 base url 覆盖能力，避免部署到跨域网关或独立 API 域名时
    // 被默认 `/finance-api` 前缀吞掉；这里顺带守护原有的去尾斜杠行为。
    vi.stubEnv("VITE_KEEYA_API_BASE_URL", "https://api.example.test/root///");
    vi.stubEnv("VITE_KEEYA_API_GATEWAY_PREFIX", "/finance-api");

    expect(buildApiUrl("/health")).toBe("https://api.example.test/root/health");
  });

  it("supports newly added backend routes without editing a frontend allowlist", () => {
    // gateway 的职责是统一前缀，不是镜像后端路由目录。
    // 这里直接守护“新增后端接口时，前端不需要再去维护一份枚举表”这个设计目标。
    vi.stubEnv("VITE_KEEYA_API_BASE_URL", "");
    vi.stubEnv("VITE_KEEYA_API_GATEWAY_PREFIX", "/finance-api");

    expect(buildApiUrl("/reports/export/prepare")).toBe("/finance-api/reports/export/prepare");
  });

  it("requires a gateway prefix env when direct API base url is absent", () => {
    // 如果既没有独立 API 域名，也没有 gateway 前缀配置，
    // 前端就无法知道该把浏览器请求挂到哪个命名空间下，这种配置必须直接失败。
    vi.stubEnv("VITE_KEEYA_API_BASE_URL", "");
    vi.stubEnv("VITE_KEEYA_API_GATEWAY_PREFIX", "");

    expect(() => buildApiUrl("/auth/context")).toThrowError(/VITE_KEEYA_API_GATEWAY_PREFIX/);
  });

  it("sends the persisted locale as a backend request header", async () => {
    // 这条测试守住“所有提交到后端的接口都带语言标记”的统一入口。
    // 业务 API 不应该让每个调用点重复拼 locale；requestJson 必须从本地持久化里读取，
    // 并把 canonical locale 放进统一 header，这样后端才能按同一口径消费。
    vi.stubEnv("VITE_KEEYA_API_BASE_URL", "");
    vi.stubEnv("VITE_KEEYA_API_GATEWAY_PREFIX", "/finance-api");
    window.localStorage.setItem("keeya_locale", "fr-FR");

    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ ok: true }), {
        headers: { "content-type": "application/json" },
        status: 200,
      }),
    );
    Object.defineProperty(globalThis, "fetch", {
      configurable: true,
      value: fetchMock,
    });

    await requestJson("/company/profile", {
      method: "GET",
    });

    const requestInit = fetchMock.mock.calls[0]?.[1] as RequestInit | undefined;
    const headers = new Headers(requestInit?.headers);

    expect(headers.get("X-Keeya-Locale")).toBe("fr-FR");
  });

  it("restores session id from cookie and backfills localStorage", () => {
    // 会话读取顺序应为 localStorage 优先、cookie 兜底。
    // 当进程重启导致 localStorage 丢失但 cookie 仍在 24 小时有效期内时，
    // 这里必须能恢复 session，并且把它回填到 localStorage，保证后续请求头注入稳定。
    document.cookie =
      "keeya_session_id=web%3Adesktop%3Acookie_session_1; path=/; max-age=86400; samesite=lax";

    const restoredSessionId = readStoredSessionId();

    expect(restoredSessionId).toBe("web:desktop:cookie_session_1");
    expect(window.localStorage.getItem("keeya_session_id")).toBe("web:desktop:cookie_session_1");
  });

  it("stores session id into localStorage and 24-hour cookie", () => {
    // 会话持久化必须双写 localStorage + cookie：
    // localStorage 负责常规同源读取，cookie 负责跨端口重启恢复。
    storeSessionId("web:desktop:session_finance");

    expect(window.localStorage.getItem("keeya_session_id")).toBe("web:desktop:session_finance");
    expect(document.cookie).toContain("keeya_session_id=web%3Adesktop%3Asession_finance");
    expect(document.cookie).toContain("max-age=86400");
  });

  it("clears session from both localStorage and cookie", () => {
    storeSessionId("web:desktop:session_finance");
    clearStoredSessionId();

    expect(window.localStorage.getItem("keeya_session_id")).toBeNull();
    expect(document.cookie).toContain("keeya_session_id=");
    expect(document.cookie).toContain("max-age=0");
  });

  it("sends the persisted session header when fetching protected source file blobs", async () => {
    // 原件预览不能让 img/object 直接裸请求受保护 URL；blob 请求必须复用
    // API client 的 session header，否则右侧预览会拿到 401 而不是文件内容。
    vi.stubEnv("VITE_KEEYA_API_BASE_URL", "");
    vi.stubEnv("VITE_KEEYA_API_GATEWAY_PREFIX", "/finance-api");
    window.localStorage.setItem("keeya_session_id", "session_finance");

    const fetchMock = vi.fn().mockResolvedValue(
      new Response(new Blob(["%PDF-1.4"], { type: "application/pdf" }), {
        headers: { "content-type": "application/pdf" },
        status: 200,
      }),
    );
    Object.defineProperty(globalThis, "fetch", {
      configurable: true,
      value: fetchMock,
    });

    const blob = await requestBlob("/finance-api/source-files/file_demo/download?disposition=inline");

    const requestInit = fetchMock.mock.calls[0]?.[1] as RequestInit | undefined;
    const headers = new Headers(requestInit?.headers);

    expect(blob.type).toBe("application/pdf");
    expect(requestInit?.credentials).toBe("include");
    expect(headers.get("X-Keeya-Session-Id")).toBe("session_finance");
    expect(headers.get("X-Keeya-Locale")).toBe("en-US");
  });

  it("formats structured permission errors with current and required roles/actions", async () => {
    vi.stubEnv("VITE_KEEYA_API_BASE_URL", "");
    vi.stubEnv("VITE_KEEYA_API_GATEWAY_PREFIX", "/finance-api");

    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          detail: {
            current_role: "employee",
            message: "permission denied",
            reason_code: "approval_decision_role_required",
            required_any_actions: ["approval.approve"],
            required_roles: ["department_head"],
          },
        }),
        {
          headers: { "content-type": "application/json" },
          status: 403,
        },
      ),
    );
    Object.defineProperty(globalThis, "fetch", {
      configurable: true,
      value: fetchMock,
    });

    await expect(
      requestJson("/approvals/approval_demo_1/approve", {
        body: { comment: "approve" },
        method: "POST",
      }),
    ).rejects.toMatchObject({
      message:
        "permission denied (current role: employee; required role: department_head; required action (any): approval.approve; reason_code: approval_decision_role_required)",
      status: 403,
    });
  });
});
