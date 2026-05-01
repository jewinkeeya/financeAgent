import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("shared button source contract", () => {
  it("keeps a native-appearance reset and explicit primary fill fallback", () => {
    const source = readProjectFile("../ui/src/components/ui/button.tsx");

    // 主按钮之前在真实页面里出现过“白底白字”的退化态；
    // 这里守住两个根因修复点：去掉浏览器原生 button appearance，
    // 并给 default variant 提供显式底色 fallback，避免渐变背景层失效时按钮变空。
    expect(source).toContain("appearance-none");
    expect(source).toContain('backgroundColor: "var(--brand-end)"');
    expect(source).toContain('borderColor: "var(--brand-end)"');
  });
});
