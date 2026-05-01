import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const webRoot = fileURLToPath(new URL("../../", import.meta.url));

const denseWorkspaceRoots = [
  "src/app/app",
  "src/app/teams/tasks",
  "src/components/workspace",
  "src/lib/upload-task-status-panel.tsx",
];
const denseListFiles = [
  "src/app/app/artifacts/invoices/page.tsx",
  "src/app/app/artifacts/reports/page.tsx",
  "src/app/app/pending/page.tsx",
  "src/app/app/approvals/page.tsx",
  "src/components/workspace/reports-list-card.tsx",
  "src/components/workspace/work-item-list.tsx",
];
const sourceExtensions = [".ts", ".tsx"];
const oversizedSpacingPattern = /\b(?:space-y|gap|p|px|py|pt|pb|mt|mb)-([6-9]|1[0-9])\b/g;
const oversizedListTextPatterns = [
  /\btext-(?:lg|xl|2xl|3xl|4xl|5xl)\b/g,
  /text-\[(?:1[7-9]|[2-9][0-9])px\]/g,
];

function readWebFile(path: string) {
  return readFileSync(`${webRoot}${path}`, "utf8");
}

function collectSourceFiles(root: string): string[] {
  const absoluteRoot = `${webRoot}${root}`;

  if (!existsSync(absoluteRoot)) {
    return [];
  }

  const files: string[] = [];

  function visit(relativePath: string) {
    const absolutePath = `${webRoot}${relativePath}`;
    const stat = statSync(absolutePath);

    if (stat.isDirectory()) {
      for (const entry of readdirSync(absolutePath)) {
        visit(`${relativePath}/${entry}`);
      }
      return;
    }

    if (sourceExtensions.some((extension) => relativePath.endsWith(extension))) {
      files.push(relativePath);
    }
  }

  visit(root);
  return files;
}

describe("design density source contract", () => {
  it("keeps workspace spacing on the 16 to 20 pixel rhythm", () => {
    const violations: string[] = [];

    // AI 编辑注释：用户要求圆角、边距和列表密度作为同一套视觉基准推进。
    // 工作台页面和 workspace 组件最多使用 Tailwind 5 档（20px）做局部留白；
    // 更大的 24px+ 间距只适合营销/欢迎页，不应回到重复操作型财务工作台。
    for (const filePath of denseWorkspaceRoots.flatMap(collectSourceFiles)) {
      const source = readWebFile(filePath);

      for (const match of source.matchAll(oversizedSpacingPattern)) {
        violations.push(`${filePath}: ${match[0]}`);
      }
    }

    expect(violations).toEqual([]);
  });

  it("keeps repeated list item typography at table scanning scale", () => {
    const violations: string[] = [];

    // AI 编辑注释：重复列表和台账卡片以扫读为主，主文本控制在 16px，
    // 辅助文本控制在 14px；Transactions 已有独立源码合同守护列表行，
    // 因此这里不扫描它的 24px KPI 汇总金额，避免把 KPI 层级误判为列表字号。
    for (const filePath of denseListFiles) {
      const source = readWebFile(filePath);

      for (const pattern of oversizedListTextPatterns) {
        for (const match of source.matchAll(pattern)) {
          violations.push(`${filePath}: ${match[0]}`);
        }
      }
    }

    expect(violations).toEqual([]);
  });
});
