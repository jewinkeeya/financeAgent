import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const webRoot = fileURLToPath(new URL("../../../../../", import.meta.url));

function readWebFile(path: string) {
  return readFileSync(`${webRoot}${path}`, "utf8");
}

describe("manual reconciliation workbench source contract", () => {
  it("uses a wide modal workbench instead of the narrow settings drawer", () => {
    const source = readWebFile("src/app/app/artifacts/transactions/[id]/manual-reconciliation-drawer.tsx");

    // AI 编辑注释：人工对账/分摊是财务人员横向比较凭证、PCG 科目和金额的工作台，
    // 不能继续复用 560px 右侧设置抽屉；这条合同防止后续改动把体验退回窄侧栏。
    expect(source).not.toContain("SettingsDrawer");
    expect(source).toContain("role=\"dialog\"");
    expect(source).toContain("w-[min(1180px,calc(100vw-32px))]");
    expect(source).toContain("max-h-[calc(100vh-32px)]");
    expect(source).toContain("lg:grid-cols-[minmax(280px,1.4fr)_minmax(240px,1fr)_160px_44px]");
    expect(source).toContain("sticky bottom-0");
  });

  it("submits apply-to-future memory only for the selected voucher PCG", () => {
    const source = readWebFile("src/app/app/artifacts/transactions/[id]/manual-reconciliation-drawer.tsx");

    // AI 编辑注释：这里锁住的是“凭证旁 PCG 科目记忆”，不是金额分摊记忆。
    // 前端必须逐行提交 `apply_pcg_to_future`，避免把整张审批单或金额拆分方式误沉淀成 memory。
    expect(source).toContain("applyPcgToFuture");
    expect(source).toContain("apply_pcg_to_future: line.applyPcgToFuture");
    expect(source).toContain("manualReconciliationApplyPcgToFuture");
  });

  it("prefills PCG from the newly selected voucher OCR suggestion", () => {
    const source = readWebFile("src/app/app/artifacts/transactions/[id]/manual-reconciliation-drawer.tsx");

    // AI 编辑注释：用户在分摊行里切换凭证时，PCG 必须跟随新凭证的 OCR 建议重置；
    // 否则旧凭证的手工科目会被悄悄带到另一张凭证，破坏“凭证级分类”的交互边界。
    expect(source).toContain("candidateChanged");
    expect(source).toContain("pcgCode: candidateChanged");
    expect(source).toContain("? (option.suggested_pcg_code ?? \"\")");
    expect(source).toContain("suggested_pcg_code: voucherLine.suggested_pcg_code ?? null");
    expect(source).toContain("allocated_pcg_code: line.pcgCode || null");
  });
});
