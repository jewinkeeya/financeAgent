import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const webRoot = fileURLToPath(new URL("../../", import.meta.url));

function readWebFile(path: string) {
  return readFileSync(`${webRoot}${path}`, "utf8");
}

describe("page background source contract", () => {
  it("keeps the light workspace page background white", () => {
    const globalStyles = readWebFile("src/app/globals.css");

    // AI 编辑注释：用户明确要求工作区背景改回白色；这里守住浅色主题的
    // `--bg-page` 真相源，避免后续页面壳层再回到截图中的浅蓝灰底。
    expect(globalStyles).toContain("--bg-page: #ffffff;");
  });
});
