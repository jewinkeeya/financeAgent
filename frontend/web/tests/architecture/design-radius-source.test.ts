import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const webRoot = fileURLToPath(new URL("../../", import.meta.url));
const scannedRoots = ["src", "../ui/src"];
const sourceExtensions = [".css", ".ts", ".tsx"];
const oversizedTailwindRadiusPattern = /rounded-\[(\d+)px\]/g;
const oversizedCssRadiusPattern = /border-radius:\s*(\d+)px/g;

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

describe("design radius source contract", () => {
  it("keeps rectangular UI radii on the 8 pixel baseline across web surfaces", () => {
    const globalStyles = readWebFile("src/app/globals.css");
    const violations: string[] = [];

    // AI 编辑注释：全站工作台现在采用 8px 作为矩形控件和容器的基准圆角。
    // 这条架构测试只扫描数字型矩形圆角；语义圆形控件应继续使用 rounded-full 或 --radius-pill，
    // 避免页面重新写出 16px、24px、28px 等大圆角后和 Transactions 页面产生两套视觉语言。
    expect(globalStyles).toContain("--radius-control: 8px;");
    expect(globalStyles).toContain("--radius-card: 8px;");
    expect(globalStyles).toContain("--radius-panel: 8px;");

    for (const filePath of scannedRoots.flatMap(collectSourceFiles)) {
      const source = readWebFile(filePath);

      for (const match of source.matchAll(oversizedTailwindRadiusPattern)) {
        const radius = Number(match[1]);
        if (radius > 8) {
          violations.push(`${filePath}: rounded-[${radius}px]`);
        }
      }

      for (const match of source.matchAll(oversizedCssRadiusPattern)) {
        const radius = Number(match[1]);
        if (radius > 8 && radius !== 999) {
          violations.push(`${filePath}: border-radius: ${radius}px`);
        }
      }
    }

    expect(violations).toEqual([]);
  });
});
