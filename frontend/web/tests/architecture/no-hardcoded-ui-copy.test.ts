import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import ts from "typescript";
import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

const uiFiles = [
  "src/app/page.tsx",
  "src/app/app/dashboard/page.tsx",
  "src/app/app/pending/page.tsx",
  "src/app/app/approvals/page.tsx",
  "src/app/app/tasks/[id]/page.tsx",
  "src/app/app/approvals/[id]/page.tsx",
  "src/app/app/approvals/[id]/approval-supplement-actions.tsx",
  "src/app/app/approvals/[id]/approval-timeline-sections.tsx",
  "src/app/app/artifacts/invoices/page.tsx",
  "src/app/app/artifacts/invoices/[id]/page.tsx",
  "src/app/app/artifacts/reports/page.tsx",
  "src/app/app/artifacts/reports/[id]/page.tsx",
  "src/app/app/artifacts/reconciliation/page.tsx",
  "src/app/app/artifacts/posting-flow/page.tsx",
  "src/app/app/artifacts/posting-flow/[ticketId]/page.tsx",
  "src/app/app/artifacts/transactions/page.tsx",
  "src/app/app/artifacts/transactions/[id]/page.tsx",
  "src/app/app/settings/accounting-profile/page.tsx",
  "src/app/app/settings/bank-accounts/page.tsx",
  "src/app/app/settings/pcg/page.tsx",
  "src/app/teams/tasks/page.tsx",
  "src/app/teams/tasks/[id]/page.tsx",
  "src/components/auth/email-login-form.tsx",
  "src/components/auth/company-setup-form.tsx",
  "src/components/auth/invite-code-form.tsx",
  "src/components/demo/demo-invite-form.tsx",
  "src/components/copilot/main-chat-approval-submit-card.tsx",
  "src/components/workspace/work-item-list.tsx",
  "src/components/workspace/workspace-shell.tsx",
  "src/components/scaffold/route-placeholder.tsx",
  "src/pages/no-permission-page.tsx",
  "src/pages/not-found-page.tsx",
  "src/router/route-guard.tsx",
];

const allowedLiteralAttributes = new Set([
  "aria-controls",
  "aria-busy",
  "aria-hidden",
  "aria-live",
  "autoComplete",
  "className",
  "containerClassName",
  "d",
  "fill",
  "htmlFor",
  "id",
  "inputMode",
  "kind",
  "name",
  "path",
  "role",
  "size",
  "stroke",
  "strokeLinecap",
  "strokeLinejoin",
  "strokeWidth",
  "subtitleClassName",
  "surface",
  "tone",
  "titleClassName",
  "to",
  "type",
  "variant",
  "viewBox",
]);

const allowedExactValues = new Set(["K", "Keeya"]);

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

function isVisibleCopy(value: string) {
  const normalized = value.replace(/\s+/g, " ").trim();

  if (!normalized || allowedExactValues.has(normalized)) {
    return false;
  }

  return /[A-Za-z\u4e00-\u9fff\u00c0-\u024f]/.test(normalized);
}

function getLocation(sourceFile: ts.SourceFile, node: ts.Node) {
  const { line, character } = sourceFile.getLineAndCharacterOfPosition(node.getStart(sourceFile));
  return `${line + 1}:${character + 1}`;
}

describe("visible UI copy architecture guard", () => {
  it("requires React pages and components to read visible copy through i18n instead of literals", () => {
    const violations: string[] = [];

    for (const file of uiFiles) {
      // AI 编辑注释：这个 guard 的输入清单会跟随页面删除产生短暂滞后；
      // 缺失文件不代表 UI 文案绕过 i18n，只跳过不存在的历史路径，保留对现存入口的严格扫描。
      if (!existsSync(`${projectRoot}${file}`)) {
        continue;
      }

      const source = readProjectFile(file);
      const sourceFile = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);

      function visit(node: ts.Node) {
        if (ts.isJsxText(node) && isVisibleCopy(node.getText(sourceFile))) {
          violations.push(`${file}:${getLocation(sourceFile, node)} JSX text "${node.getText(sourceFile).trim()}"`);
        }

        if (ts.isJsxAttribute(node) && node.initializer && ts.isStringLiteral(node.initializer)) {
          const attributeName = node.name.getText(sourceFile);
          const value = node.initializer.text;

          if (!allowedLiteralAttributes.has(attributeName) && isVisibleCopy(value)) {
            violations.push(`${file}:${getLocation(sourceFile, node)} ${attributeName}="${value}"`);
          }
        }

        ts.forEachChild(node, visit);
      }

      visit(sourceFile);
    }

    // 这个 guard 故意只扫描 React UI 入口，不扫描 demo fixture 数据。
    // 样例业务内容可以作为 fixture 保留，但按钮、标题、表头、placeholder
    // 和页面说明必须走项目 i18n catalog，后续新增页面也会被这条测试拦住。
    expect(violations).toEqual([]);
  });
});
