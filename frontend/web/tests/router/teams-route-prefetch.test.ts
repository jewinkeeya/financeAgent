import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("Teams route module prefetch contract", () => {
  it("prefetches sibling Teams route modules after the Teams shell mounts", () => {
    const teamsLayoutSource = readProjectFile("src/app/teams/layout.tsx");

    // 中文注释：Teams 顶部 tab 切换时宿主可能重建 iframe，也可能只做前端路由跳转。
    // layout 挂载后预取相邻 Teams 页面模块，可以避免 Approvals / Settings / Tasks
    // 首次互切时再等待 JS chunk。
    expect(teamsLayoutSource).toContain("prefetchTeamsRouteModules");
    expect(teamsLayoutSource).toContain('import("@/app/teams/approvals/page")');
    expect(teamsLayoutSource).toContain('import("@/app/teams/settings/page")');
    expect(teamsLayoutSource).toContain('import("@/app/teams/tasks/page")');
    expect(teamsLayoutSource).toContain('import("@/app/teams/tasks/[id]/page")');
  });
});
