import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const webRoot = fileURLToPath(new URL("../../../", import.meta.url));

function readWebFile(path: string) {
  return readFileSync(`${webRoot}${path}`, "utf8");
}

describe("invoice detail typography", () => {
  it("keeps uploaded time, section headings, and content on the compact detail scale", () => {
    const source = readWebFile("src/app/app/artifacts/invoices/[id]/page.tsx");

    // AI 编辑注释：凭证详情页左侧是反复核对的工作台信息，不是营销展示页。
    // 用户明确要求上传时间为 13px，卡片标题为 16px；
    // 本次只收紧字段间距，字段列表和空态仍保持 14px，避免可读性被压低。
    // 这里用源码合同锁定这些视觉层级，避免 OCR 字段区再次回到过大的展示字号。
    expect(source).toContain("text-[13px] font-semibold text-[color:var(--muted)]");
    expect(source).toContain("text-[16px] font-extrabold tracking-normal text-[color:var(--ink)]");
    expect(source).toContain("INVOICE_DETAIL_FACT_LABEL_CLASS_NAME");
    expect(source).toContain("text-[14px] font-semibold leading-5 text-[color:var(--muted)]");
    expect(source).toContain("font-extrabold leading-5 text-[color:var(--ink)]");
    expect(source).toContain("font-semibold leading-5 text-[color:var(--ink)]");
    expect(source).toContain("px-4 py-3 text-[14px] font-semibold text-[color:var(--ink)]");

    for (const oversizedToken of ["text-[21px]", "text-[22px]", "text-[18px]", "text-[15px]", "text-[34px]", "text-lg"]) {
      expect(source).not.toContain(oversizedToken);
    }
  });

  it("avoids force-breaking supplier names and gives long fact rows the full card width when needed", () => {
    const source = readWebFile("src/app/app/artifacts/invoices/[id]/page.tsx");

    // AI 编辑注释：用户反馈带空格的商户名在 OCR 详情卡里被拆成多行竖排，
    // 根因不是文本本身过长，而是标题用了 `break-all`、最后一条 fact 又被硬塞进半宽列。
    // 这里锁定两个排版约束：标题不能按字符强拆，长 fact 行需要能占满两列空间。
    expect(source).not.toContain('className="min-w-0 break-all text-[20px] font-extrabold tracking-[-0.03em] text-[color:var(--ink)]"');
    expect(source).toContain("min-w-0 break-words text-[20px] font-extrabold tracking-[-0.03em] text-[color:var(--ink)]");
    expect(source).toContain("getSummaryItemClassName(row.layout)");
    expect(source).toContain('layout === "full-width" ? "md:col-span-2" : ""');
    expect(source).toContain('row.valueWrap === "nowrap" ? "whitespace-nowrap" : "break-words"');
  });
});
