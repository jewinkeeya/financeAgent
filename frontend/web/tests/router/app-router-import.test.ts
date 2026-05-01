import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

function resolveAliasImportToProjectPath(specifier: string) {
  return `${projectRoot}${specifier.replace("@/", "src/")}.tsx`;
}

describe("app router page import contract", () => {
  it("loads route modules lazily and only references files that exist on disk", () => {
    const routerSource = readProjectFile("src/router/app-router.tsx");
    const directRouteImports = Array.from(
      routerSource.matchAll(/import\s+\w+\s+from\s+"(@\/app\/[^"]+\/(?:page|layout))";/g),
      (match) => match[1],
    );
    const lazyRouteSpecifiers = Array.from(
      routerSource.matchAll(/lazy\(\(\) => import\("(@\/app\/[^"]+\/(?:page|layout))"\)\)/g),
      (match) => match[1],
    );

    // 中文注释：app-router 是 Teams iframe 和桌面端共同的入口，不能静态引入所有页面。
    // 否则 Teams 切换 tab 时会先下载/执行桌面端工作区代码，表现为一段明显空白。
    expect(directRouteImports).toEqual([]);
    expect(lazyRouteSpecifiers.length).toBeGreaterThan(0);
    expect(
      lazyRouteSpecifiers.filter((specifier) => !existsSync(resolveAliasImportToProjectPath(specifier))),
    ).toEqual([]);
  });

  it("routes the root path through the shared landing redirect instead of the demo index page", () => {
    const routerSource = readProjectFile("src/router/app-router.tsx");

    // 中文注释：`/` 的目标状态不是渲染公开 scaffold 页面，而是复用 `/app`
    // 相同的登录后分流逻辑。这个源码 contract 避免后续再次把 Home 页面接回根路径。
    expect(routerSource).not.toContain('lazy(() => import("@/app/page"))');
    expect(routerSource).toContain('<Route element={<DefaultAppLandingRedirect />} path="/" />');
  });

  it("registers Reconciliation as an independent artifacts route", () => {
    const routerSource = readProjectFile("src/router/app-router.tsx");

    // AI 编辑注释：Reconciliation 页面的主对象是 approval_transaction_matches，
    // 因此 Router 必须有独立 route module，不能只通过 transactions query 参数承接。
    expect(routerSource).toContain('lazy(() => import("@/app/app/artifacts/reconciliation/page"))');
    expect(routerSource).toContain('path="artifacts/reconciliation"');
  });

  it("registers Posting Flow list and detail as independent artifacts routes", () => {
    const routerSource = readProjectFile("src/router/app-router.tsx");

    // AI 编辑注释：Posting Flow 不是 Reconciliation 或 Transactions 的子筛选。
    // Router 必须懒加载独立 list/detail modules，才能让 route guard 和导航
    // 对 `posting.view` 使用单独口径。
    expect(routerSource).toContain('lazy(() => import("@/app/app/artifacts/posting-flow/page"))');
    expect(routerSource).toContain('lazy(() => import("@/app/app/artifacts/posting-flow/[ticketId]/page"))');
    expect(routerSource).toContain('path="artifacts/posting-flow"');
    expect(routerSource).toContain('path="artifacts/posting-flow/:ticketId"');
  });
});
