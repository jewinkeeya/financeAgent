import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import {
  cloneMainChatArchivedMessages,
  countRenderableMainChatMessages,
  decideMainChatHistoryRestore,
  restoreArchivedMainChatMessagesToLatestEmptyAgent,
} from "@/components/copilot/main-chat-history-restore-policy";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("main chat history restore", () => {
  it("fetches remote history when the thread is empty and no cached archive is available", () => {
    expect(
      decideMainChatHistoryRestore({
        cachedArchivedMessageCount: 0,
        hasRequestedRemoteHistory: false,
        isRemoteFetchInFlight: false,
        liveMessageCount: 0,
      }),
    ).toEqual({ type: "fetch_remote" });
  });

  it("reapplies cached archived messages when CopilotKit reconnect clears the thread", () => {
    expect(
      decideMainChatHistoryRestore({
        cachedArchivedMessageCount: 2,
        hasRequestedRemoteHistory: true,
        isRemoteFetchInFlight: false,
        liveMessageCount: 0,
      }),
    ).toEqual({ type: "apply_cached" });
  });

  it("skips replay when the user already has live messages in the current thread", () => {
    expect(
      decideMainChatHistoryRestore({
        cachedArchivedMessageCount: 2,
        hasRequestedRemoteHistory: true,
        isRemoteFetchInFlight: false,
        liveMessageCount: 1,
      }),
    ).toEqual({ type: "skip" });
  });

  it("still fetches remote history when the live thread only contains non-renderable runtime frames", () => {
    expect(
      decideMainChatHistoryRestore({
        cachedArchivedMessageCount: 0,
        hasRequestedRemoteHistory: false,
        isRemoteFetchInFlight: false,
        liveMessageCount: countRenderableMainChatMessages([
          { role: "tool" },
          { role: "tool_call_result" },
          { role: "system" },
        ]),
      }),
    ).toEqual({ type: "fetch_remote" });
  });

  it("counts only user and assistant messages as renderable conversation content", () => {
    expect(
      countRenderableMainChatMessages([
        { role: "tool" },
        { role: "tool_call_result" },
        { role: "assistant" },
        { role: "user" },
        { role: "system" },
        {},
      ]),
    ).toBe(2);
  });

  it("restores remote history into the latest agent when CopilotKit swaps thread clones mid-flight", () => {
    const requestedAgentCalls: Array<Array<{ id: string; role: string }>> = [];
    const latestAgentCalls: Array<Array<{ id: string; role: string }>> = [];
    const requestedByAgent = {
      messages: [] as Array<{ id: string; role: string }>,
      setMessages(messages: Array<{ id: string; role: string }>) {
        requestedAgentCalls.push(messages);
      },
    };
    const latestAgent = {
      messages: [] as Array<{ id: string; role: string }>,
      setMessages(messages: Array<{ id: string; role: string }>) {
        latestAgentCalls.push(messages);
      },
    };
    const archivedMessages = [{ id: "assistant-1", role: "assistant" }];

    expect(
      restoreArchivedMainChatMessagesToLatestEmptyAgent({
        archivedMessages,
        latestAgent,
        requestedByAgent,
      }),
    ).toBe(true);
    expect(requestedAgentCalls).toEqual([]);
    expect(latestAgentCalls).toEqual([[{ id: "assistant-1", role: "assistant" }]]);
  });

  it("keeps the archived snapshot isolated from runtime mutations after replay", () => {
    const archivedMessages = [
      {
        content: [{ text: "hello", type: "text" }],
        id: "assistant-1",
        role: "assistant",
      },
    ];
    const clonedMessages = cloneMainChatArchivedMessages(archivedMessages);

    (clonedMessages[0]?.content as Array<{ text: string; type: string }>)[0]!.text = "mutated";

    expect(
      (archivedMessages[0]?.content as Array<{ text: string; type: string }>)[0]?.text,
    ).toBe("hello");
  });
});

describe("main chat history restore contract", () => {
  it("uses imperative agent subscription instead of top-level rerender-on-stream updates", () => {
    const source = readProjectFile("src/components/copilot/use-main-chat-history-restore.ts");

    expect(source).toContain("decideMainChatHistoryRestore");
    expect(source).toContain("cachedArchivedMessagesRef");
    expect(source).toContain("MAIN_CHAT_HISTORY_PAGE_SIZE = 20");
    expect(source).toContain("loadOlderHistory");
    expect(source).toContain("beforeSequenceNo");
    expect(source).toContain("agent.subscribe");
    expect(source).toContain("onMessagesChanged");
    expect(source).toContain("updates: []");
    expect(source).toContain('decision.type === "apply_cached"');
    expect(source).toContain("agent.setMessages");
    expect(source).toContain("countRenderableMainChatMessages(agent.messages)");
    expect(source).toContain("latestAgentRef.current = agent");
    expect(source).toContain("const requestedByAgent = agent");
    expect(source).toContain("restoreArchivedMainChatMessagesToLatestEmptyAgent");
    expect(source).toContain("scrollHeightBeforePrepend");
    expect(source).toContain("scrollTopBeforePrepend");
    expect(source).toContain("targetScrollTop");
    expect(source).toContain("restoreMainChatPrependAnchor");
    expect(source).toContain("stabilizeMainChatScrollTop");
    expect(source).toContain("MAIN_CHAT_PREPEND_RESTORE_MAX_WAIT_MS");
    expect(source).toContain("MAIN_CHAT_PREPEND_STABILIZE_MIN_DURATION_MS");
    expect(source).toContain("MAIN_CHAT_PREPEND_TARGET_SCROLL_RETENTION_MS");
    expect(source).toContain("remainingDurationMs");
    expect(source).toContain("activeHistoryScrollProtectionIdRef");
    expect(source).toContain("cancelHistoryPrependProtection");
    expect(source).toContain("protectionSessionId");
    expect(source).not.toContain("liveMessageCount: agent.messages?.length ?? 0");
    expect(source).not.toContain("(agent.messages?.length ?? 0) > 0");
    expect(source).not.toContain("MAIN_CHAT_PREPEND_STABILIZE_FRAME_COUNT");
    expect(source).not.toContain("window.setTimeout");
    expect(source).not.toContain("UseAgentUpdate.OnMessagesChanged");
  });

  it("keeps a stable scroll slot so pagination loading does not remount the chat scroller", () => {
    const source = readProjectFile("src/components/copilot/main-chat-copilot.tsx");
    const restoreSource = readProjectFile("src/components/copilot/use-main-chat-history-restore.ts");
    const slotSource = readProjectFile(
      "src/components/copilot/stable-main-chat-scroll-view-slot.tsx",
    );
    const mainChatViewSignature = source.slice(
      source.indexOf("function KeeyaMainChatView({"),
      source.indexOf("}: KeeyaMainChatViewProps) {"),
    );

    expect(source).toContain("useStableMainChatViewSlot");
    expect(source).toContain("chatView={chatViewSlot");
    expect(source).not.toContain("chatView={\n        ((props: CopilotChatViewProps) => (");
    expect(source).toContain("useStableMainChatScrollViewSlot");
    expect(source).toContain("scrollView={scrollViewSlot");
    expect(source).toContain("hasOlderHistory");
    expect(source).toContain("isLoadingOlderHistory");
    expect(source).toContain("onLoadOlderHistory");
    expect(source).toContain("onScrollCapture={handleHistoryScrollCapture}");
    expect(source).toContain("shouldLoadOlderMainChatHistory");
    expect(source).toContain("historyPrependAnchorRef");
    expect(source).toContain("scrollElementRef");
    expect(source).toContain("handleSubmitLatestMessage");
    expect(source).toContain("historyPrependAnchorRef.current = null");
    expect(source).toContain("cancelHistoryPrependProtection");
    expect(mainChatViewSignature).toContain(
      "onCancelHistoryPrependProtection: cancelHistoryPrependProtection",
    );
    expect(mainChatViewSignature).not.toContain("onCancelHistoryPrependProtection,");
    expect(source).toContain("isScrollingUp");
    expect(source).toContain("isScrollingUp && shouldLoadOlderMainChatHistory");
    expect(source).toContain("pendingHistoryLoadFrameRef");
    expect(source).toContain("pendingHistoryLoadFrameRef.current = window.requestAnimationFrame");
    expect(source).not.toContain("autoScroll={false}");
    expect(source).toContain("scrollElement.scrollTop = scrollElement.scrollHeight");
    expect(slotSource).toContain("onHistoryScrollIntent");
    expect(slotSource).toContain("welcomeMessage");
    expect(slotSource).toContain("historyRestoreStatus");
    expect(slotSource).toContain('historyRestoreStatus === "resolved" || historyRestoreStatus === "error"');
    expect(slotSource).toContain("!stateRef.current.hasOlderHistory");
    expect(slotSource).toContain("StableMainChatWelcomeMessage");
    expect(source).toContain("useSyncExternalStore");
    expect(source).toContain("notifyMainChatViewStateSubscribers");
    expect(slotSource).toContain("useSyncExternalStore");
    expect(slotSource).toContain("notifyMainChatScrollViewStateSubscribers");
    expect(slotSource).toContain("stateVersion");
    expect(slotSource).toContain("pendingLoadFrameIdRef");
    expect(slotSource).toContain("requestAnimationFrame");
    expect(slotSource).toContain("targetScrollTop");
    expect(slotSource).toContain("resolveMainChatPrependTargetScrollTop");
    expect(slotSource).toContain("scrollElementRef.current");
    expect(slotSource).toContain("}, []);");
    expect(slotSource).toContain('initial="instant"');
    expect(slotSource).toContain('resize="instant"');
    expect(source).toContain("historyRestoreStatus");
    expect(restoreSource).toContain("setHistoryRestoreStatus");
    expect(restoreSource).toContain('setHistoryRestoreStatus("loading")');
    expect(restoreSource).toContain('setHistoryRestoreStatus("resolved")');
    expect(restoreSource).toContain('setHistoryRestoreStatus("error")');
    expect(restoreSource).toContain("isHistoryRestoreMountedRef");
    expect(restoreSource).toContain("historyRestoreRequestSequenceRef");
  });
});
