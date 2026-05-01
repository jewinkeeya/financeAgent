import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

/**
 * 读取前端工程源码，使用源码契约测试兜住交互约束。
 * 当前仓库没有浏览器级焦点回归测试环境，因此这里直接校验组件装配方式是否稳定。
 */
function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("composer focus contract", () => {
  const mainChatSource = readProjectFile("src/components/copilot/main-chat-copilot.tsx");
  const stableSlotSource = readProjectFile(
    "src/components/copilot/stable-composer-input-slot.tsx",
  );
  const workspacePanelSource = readProjectFile(
    "src/components/copilot/workspace-copilot-panel.tsx",
  );

  it("keeps main chat and workspace composer slots stable across send state changes", () => {
    expect(stableSlotSource).toContain("useStableComposerInputSlot");
    expect(stableSlotSource).toContain("stateRef.current = state");
    expect(stableSlotSource).toContain("slotRef.current === null");
    expect(stableSlotSource).toContain("<KeeyaComposerInput");

    expect(mainChatSource).toContain("useStableComposerInputSlot(");
    expect(mainChatSource).toContain('"KeeyaComposerInputSlot"');
    expect(mainChatSource).not.toContain("const inputSlot = useMemo(() => {");

    expect(workspacePanelSource).toContain("useStableComposerInputSlot(");
    expect(workspacePanelSource).toContain('"KeeyaWorkspaceComposerInputSlot"');
    expect(workspacePanelSource).not.toContain("const inputSlot = useMemo(() => {");
  });
});
