import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const webRoot = fileURLToPath(new URL("../../../", import.meta.url));

function readWebFile(path: string) {
  return readFileSync(`${webRoot}${path}`, "utf8");
}

describe("invoice detail preview layout", () => {
  it("places the source preview below extracted information and line items", () => {
    const pageSource = readWebFile("src/app/app/artifacts/invoices/[id]/page.tsx");
    const previewSource = readWebFile("src/components/workspace/invoice-document-sheet.tsx");

    // AI 编辑注释：用户明确要求把右侧原件预览下挂到信息区下方。
    // 详情页不再创建桌面双栏，也不再让空预览占住右侧列挤窄 OCR 字段。
    expect(pageSource).toContain('section className="space-y-4"');
    expect(pageSource).not.toContain("xl:grid-cols-[minmax(0,1fr)_minmax(360px,0.82fr)]");
    expect(pageSource).not.toContain("xl:col-start-2");
    expect(pageSource).not.toContain("xl:sticky");
    expect(pageSource).not.toContain("xl:col-span-2 xl:row-start-1");
    expect(pageSource).toContain("inline-flex text-[13px] font-semibold text-[color:var(--accent)] underline-offset-4 hover:underline");
    expect(pageSource.indexOf('t("lineItemsTitle")')).toBeLessThan(pageSource.indexOf("inline-flex text-[13px]"));
    expect(pageSource.indexOf("inline-flex text-[13px]")).toBeLessThan(pageSource.indexOf("<InvoiceDocumentSheet"));
    expect(pageSource).not.toContain('className="mt-4 w-full xl:mt-auto"');
    expect(pageSource).not.toContain("xl:mt-auto");
    expect(pageSource).not.toContain("shadow-[0_24px_56px");
    expect(pageSource).not.toContain("bg-[linear-gradient(180deg,rgba(255,255,255,0.72)");

    // AI 编辑注释：预览本身是原始图片/PDF，不再包多层装饰卡片。
    expect(previewSource).toContain("max-h-[calc(100vh-6rem)]");
    expect(previewSource).not.toContain("mx-auto max-w-[520px]");
    expect(previewSource).not.toContain("shadow-[0_18px_44px");
  });
});
