import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("teams personal app route source contract", () => {
  it("registers approvals, tasks, and settings as top-level teams routes while keeping legacy dashboard deeplinks", () => {
    const routerSource = readProjectFile("src/router/app-router.tsx");
    const scaffoldSource = readProjectFile("src/lib/scaffold-routes.ts");

    // 中文注释：当前 Teams Personal App 的导航结构已经调整为 Chat=Bot、
    // Approvals/Tasks/Settings=Tabs。
    // 这里继续保留 `/teams/dashboard` 旧 deeplink 的跳转位，但不再把它放进新的
    // Teams 脚手架清单，避免用户在 Teams 里看到不符合 PRD 的 dashboard 入口。
    expect(routerSource).toContain('to="/teams/tasks"');
    expect(routerSource).toContain('path="dashboard"');
    expect(routerSource).toContain('path="approvals"');
    expect(routerSource).toContain('path="approvals/:role/draft/:id"');
    expect(routerSource).toContain('path="approvals/draft/:id"');
    expect(routerSource).toContain('path="approvals/:role/:id"');
    expect(routerSource).toContain('path="approvals/:id"');
    expect(routerSource).toContain('path="settings"');
    expect(routerSource).toContain('path="tasks"');
    expect(routerSource).toContain('path="tasks/:id"');
    expect(scaffoldSource).not.toContain('path: "/teams/dashboard"');
    expect(scaffoldSource).toContain('path: "/teams/approvals"');
    expect(scaffoldSource).toContain('path: "/teams/settings"');
    expect(scaffoldSource).toContain('path: "/teams/tasks"');
  });
});
