import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("chat submission queue wiring contract", () => {
  it("routes both chat surfaces through the shared queue hook", () => {
    const mainChatSource = readProjectFile("src/components/copilot/main-chat-copilot.tsx");
    const stableSlotSource = readProjectFile(
      "src/components/copilot/stable-composer-input-slot.tsx",
    );
    const workspacePanelSource = readProjectFile("src/components/copilot/workspace-copilot-panel.tsx");

    expect(mainChatSource).toContain("useChatSubmissionQueue");
    expect(mainChatSource).toContain("queuedSubmissions,");
    expect(mainChatSource).toContain("useStableComposerInputSlot");
    expect(workspacePanelSource).toContain("useChatSubmissionQueue");
    expect(workspacePanelSource).toContain("queuedSubmissions,");
    expect(workspacePanelSource).toContain("useStableComposerInputSlot");
    expect(stableSlotSource).toContain("queuedSubmissions={latestState.queuedSubmissions}");
  });

  it("renders queued submissions inside the composer shell", () => {
    const composerSource = readProjectFile("src/components/copilot/keeya-copilot-composer.tsx");

    expect(composerSource).toContain("KeeyaQueuedSubmissionList");
    expect(composerSource).toContain("onQueueMessage");
    expect(composerSource).toContain("onRemoveQueuedSubmission");
  });
});
