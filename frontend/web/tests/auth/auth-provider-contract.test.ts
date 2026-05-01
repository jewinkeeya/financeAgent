import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("auth provider logout contract", () => {
  it("clears auth state in a finally block and drops in-flight auth context requests", () => {
    const source = readProjectFile("src/auth/auth-provider.tsx");

    // 退出不应该依赖后端响应成功才清理前端状态；否则网络失败时用户仍会停留在
    // 已登录壳子里。这里守住“finally 清状态 + 清 in-flight 请求”的恢复契约。
    expect(source).toContain("resetAuthContextRequestDeduper");
    expect(source).toContain("try {");
    expect(source).toContain("await logout();");
    expect(source).toContain("} finally {");
    expect(source).toContain("setAuthContext(null);");
    expect(source).toContain('setStatus("unauthenticated");');
    expect(source).toContain("setError(null);");
  });

  it("keeps Teams auth failures inside the Teams surface instead of falling back to web login", () => {
    const source = readProjectFile("src/auth/auth-provider.tsx");

    // 中文注释：Teams Personal Tab 的产品边界要求“不要出现 Web 登录/注册页”。
    // 这里守住 provider 至少区分出一类 Teams 专用认证失败状态，供 route guard
    // 跳到 Teams 内部状态页，而不是继续走 requires_login -> /login。
    expect(source).toContain('type TeamsAutoAuthState = "access_denied" | "auth_unavailable" | "idle"');
    expect(source).toContain('setTeamsAutoAuthState("auth_unavailable");');
  });

  it("uses cached Teams auth context as the initial state before background restore", () => {
    const source = readProjectFile("src/auth/auth-provider.tsx");

    // 中文注释：Teams 顶部 tab 切换可能重新加载 iframe。如果每次都等
    // `/auth/context` 返回后再渲染，用户会先看到一段空白/全屏 checking session。
    // Provider 必须允许同一个 `teams:tab:*` session 的短缓存先通过 route guard，
    // 同时后台仍然执行正式 restore，保证后端鉴权仍是最终真相。
    expect(source).toContain("readCachedTeamsAuthContext");
    expect(source).toContain("storeCachedTeamsAuthContext");
    expect(source).toContain("clearCachedTeamsAuthContext");
    expect(source).toContain("readInitialAuthState");
    expect(source).toContain('currentStatus === "authenticated" ? currentStatus : "loading"');
  });
});
