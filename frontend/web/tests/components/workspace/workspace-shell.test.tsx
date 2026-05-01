import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("workspace shell logout entry", () => {
  it("keeps settings as the only bottom sidebar action and leaves logout to the settings page", () => {
    const source = readProjectFile("src/components/workspace/workspace-shell.tsx");

    // 既然 settings 页面已经内置统一的退出行，workspace shell 底部
    // 就只保留“进入 Settings”的导航入口，避免同一层级重复出现第二个退出动作。
    expect(source).toContain("authContext ? toWebAuthContext(authContext) : null");
    expect(source).not.toContain('const logoutLabel = tNavigation("logout");');
    expect(source).not.toContain("await signOut();");
    expect(source).not.toContain("aria-label={logoutLabel}");
    expect(source).not.toContain('name="logout"');
  });

  it("keeps expanded sidebar icons visually at least as strong as the 16px navigation labels", () => {
    const source = readProjectFile("src/components/workspace/workspace-shell.tsx");

    // 展开态一级导航文案已经提升到 16px，线性图标如果仍然只给 16px 盒子，
    // 视觉上会比文字更小一档。这里要求展开态图标继续上提到 20px，
    // 并配合更粗一点的 stroke，让图标在视觉上至少和文字一样站得住。
    expect(source).toContain('collapsed ? "h-6 w-6 shrink-0" : "h-5 w-5 shrink-0"');
    expect(source).toContain("strokeWidth: collapsed ? 2 : 2.2");
    expect(source).not.toContain('collapsed ? "h-6 w-6 shrink-0" : "h-4 w-4 shrink-0"');
  });

  it("uses tighter responsive workspace gutters instead of the previous oversized fixed padding", () => {
    const source = readProjectFile("src/components/workspace/workspace-shell.tsx");

    // 工作区内容区现在要收敛到“手机 16px、Pad/桌面 20px”这套 gutter，
    // 不能继续保留之前桌面固定 40px / 28px 的大留白，否则标题上方、侧栏右侧和页面底部都会显得过空。
    expect(source).toContain('px-4 pt-4 pb-4 md:px-5 md:pt-5 md:pb-5');
    expect(source).toContain('px-4 py-4 md:px-5 md:py-5');
    expect(source).not.toContain('px-10 pt-7 pb-6');
    expect(source).not.toContain('px-10 py-7');
  });

  it("loads the sidebar Pending badge from the backend inbox instead of dashboard demo summary", () => {
    const source = readProjectFile("src/components/workspace/workspace-shell.tsx");

    // 左侧 Pending 徽标必须反映真实 inbox count。这里要求 shell 直接读取
    // Task Inbox API，而不是继续通过 workspace-demo-data.getDashboardSummary()
    // 拿 demo urgentWorkItems 数量。
    expect(source).toContain('import { fetchTaskInbox } from "@/lib/tasks-api";');
    expect(source).not.toContain("getDashboardSummary");
    expect(source).not.toContain("summary.urgentWorkItems");
  });

  it("uses matching Lucide glyphs for the three sidebar icons that previously looked uneven", () => {
    const source = readProjectFile("src/components/workspace/workspace-shell.tsx");

    // 这三个图标是用户直接反馈“宽高不一致、观感不好”的导航项。
    // 这里要求统一切到 Lucide 的 24x24 glyph 盒子，避免继续混用手写 path，
    // 让 Approvals / Transactions / Invoices 在展开态和折叠态都保持更一致的占位。
    expect(source).toContain('import { Icon, type IconifyIcon } from "@iconify/react/dist/offline";');
    expect(source).toContain('import clipboardCheck from "@iconify-icons/lucide/clipboard-check";');
    expect(source).toContain('import receipt from "@iconify-icons/lucide/receipt";');
    expect(source).toContain('import fileText from "@iconify-icons/lucide/file-text";');
    expect(source).toContain('approval: "lucide:clipboard-check"');
    expect(source).toContain('receipt: "lucide:receipt"');
    expect(source).toContain('document: "lucide:file-text"');
    expect(source).not.toContain('case "approval":');
    expect(source).not.toContain('case "receipt":');
    expect(source).not.toContain('case "document":');
  });

  it("removes workspace assistant from list root routes while keeping it on detail routes", () => {
    const source = readProjectFile("src/components/workspace/workspace-shell.tsx");

    // AI 编辑注释：用户确认列表页不再保留右侧聊天框，详情页仍保留上下文助手。
    // 这里用壳层源码契约锁住 IA 边界：审批、流水/对账、凭证、报表这些
    // “列表根路由”必须把主画布宽度还给业务表格和目录卡片；只有进入具体对象详情后，
    // 才继续显示 assistant rail 来解释风险、证据或版本。
    expect(source).toContain("assistantHiddenListRoutes");
    expect(source).toContain('"/app/approvals"');
    expect(source).toContain('"/app/artifacts/transactions"');
    expect(source).toContain('"/app/artifacts/reconciliation"');
    expect(source).toContain('"/app/artifacts/invoices"');
    expect(source).toContain('"/app/artifacts/reports"');
    expect(source).toContain("assistantHiddenListRoutes.has(pathname)");
    expect(source).toContain("assistantRetainedDetailRoutePrefixes");
    expect(source).toContain('"/app/approvals/"');
    expect(source).toContain('"/app/artifacts/transactions/"');
    expect(source).toContain('"/app/artifacts/invoices/"');
    expect(source).toContain('"/app/artifacts/reports/"');
    expect(source).toContain("pathname.startsWith(prefix)");
  });
});
