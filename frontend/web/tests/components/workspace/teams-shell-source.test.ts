import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("teams shell source contract", () => {
  it("keeps Tasks and Settings as in-iframe React routes instead of Teams static tabs", () => {
    const source = readProjectFile("src/components/workspace/teams-shell.tsx");

    // 中文注释：Teams Web 切换 manifest static tab 时会重建 iframe，导致 React
    // runtime 和懒加载 chunk 重新下载/执行。Teams shell 必须提供同 iframe 内部
    // 导航，让 Tasks/Settings 的切换走 React Router，避免用户看到长时间空白。
    expect(source).toContain("NavLink");
    expect(source).toContain('to="/teams/tasks"');
    expect(source).toContain('to="/teams/settings"');
    expect(source).toContain('useTranslations("teams")');
    expect(source).toContain('useTranslations("navigation")');
  });
});
