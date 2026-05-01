import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("route guard contract", () => {
  it("reuses the route decision redirect target for requires_login flows", () => {
    const source = readProjectFile("src/router/route-guard.tsx");

    // 中文注释：Teams surface 需要把未登录态留在 `/teams/*` 内部，
    // 因此 guard 不能再无条件重算 `/login?next=...`，而必须尊重
    // route-access 已经给出的 redirectTo 结果。
    expect(source).toContain('if (decision.status === "requires_login") {');
    expect(source).toContain("return <Navigate replace to={decision.redirectTo} />;");
  });

  it("passes desktop shell context into the centralized route decision", () => {
    const source = readProjectFile("src/router/route-guard.tsx");

    // 中文注释：Desktop 禁止访问邀请/激活页的规则必须落在 route guard 进入页面懒加载之前。
    // 这个源码契约防止后续维护只改纯函数测试，却忘记把 Tauri 宿主识别传进真实守卫链路。
    expect(source).toContain("detectBrowserClientPlatform");
    expect(source).toContain("isDesktopBlockedInvitationRoute(location.pathname)");
    expect(source).toContain("{ clientSurface }");
  });
});
