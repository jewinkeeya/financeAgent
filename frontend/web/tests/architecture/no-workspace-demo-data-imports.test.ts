import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("production source does not depend on workspace demo data", () => {
  it("removes workspace-demo-data from current production entry points", () => {
    // AI 编辑注释：这些文件都已经是正式工作台入口或被正式页面直接复用的共享组件。
    // 一旦这里继续引用 workspace-demo-data，用户看到的就会是伪造的业务数量、
    // 演示票据或假欢迎信息，因此用源码守卫把当前已知残留一次性锁死。
    const guardedFiles = [
      "src/app/app/artifacts/invoices/page.tsx",
      "src/app/app/artifacts/invoices/[id]/page.tsx",
      "src/app/app/chat/page.tsx",
      "src/app/app/dashboard/page.tsx",
      "src/components/copilot/main-chat-copilot.tsx",
      "src/components/copilot/main-chat-quick-actions.ts",
      "src/components/copilot/workspace-copilot-panel.tsx",
      "src/components/workspace/status-badge.tsx",
      "src/components/workspace/work-item-list.tsx",
      "src/components/workspace/workspace-shell.tsx",
      "src/lib/invoices-display.ts",
    ];

    for (const path of guardedFiles) {
      expect(readProjectFile(path)).not.toContain("workspace-demo-data");
    }
  });
});
