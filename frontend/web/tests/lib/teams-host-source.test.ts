import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("teams host source contract", () => {
  it("loads the Teams SDK through Vite's bundled module graph", () => {
    const teamsHostSource = readProjectFile("src/lib/teams-host.ts");

    // 中文注释：Teams Personal Tab 的 SSO 第一跳必须真正加载 Teams SDK。
    // 由于 `frontend/web` 已经显式依赖 `@microsoft/teams-js`，这里必须让 Vite
    // 在构建阶段解析并打包该依赖；如果继续使用 `@vite-ignore`，浏览器会原样执行
    // 裸 specifier 动态导入，Teams 运行时就会在取 token 前报
    // "Failed to resolve module specifier '@microsoft/teams-js'"。
    expect(teamsHostSource).toContain('import("@microsoft/teams-js")');
    expect(teamsHostSource).not.toContain("@vite-ignore");
    expect(teamsHostSource).not.toContain("optionalTeamsSdkSpecifier");
    expect(teamsHostSource).not.toContain('typeof import("@microsoft/teams-js")');
  });
});
