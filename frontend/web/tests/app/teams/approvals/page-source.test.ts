import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("teams approvals page source contract", () => {
  it("reuses canonical workspace approval list content and redirects subPageId deeplinks to detail", () => {
    // 中文注释：Teams Personal Tab 这次只补“审批单入口”和同款列表体验，
    // 不能在 `/app/teams` 目录里再复制一份审批列表实现；同时从 Bot deeplink
    // 打开 approvals tab 时，也要能读取 Teams context 里的 `subPageId`
    // 并自动切到现有详情路由，而不是把用户停在列表页。
    expect(existsSync(`${projectRoot}src/app/teams/approvals/page.tsx`)).toBe(true);

    const teamsPageSource = readProjectFile("src/app/teams/approvals/page.tsx");

    expect(teamsPageSource).toContain('import { ApprovalListContent } from "@/app/app/approvals/page";');
    expect(teamsPageSource).toContain("<ApprovalListContent />");
    expect(teamsPageSource).not.toContain("<ApprovalListPage");
    expect(teamsPageSource).toContain('import("@microsoft/teams-js")');
    expect(teamsPageSource).toContain("context.page?.subPageId");
    expect(teamsPageSource).toContain('to={detailHref}');
  });
});
