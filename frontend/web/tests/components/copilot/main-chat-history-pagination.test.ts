import { describe, expect, it } from "vitest";

import {
  MAIN_CHAT_HISTORY_TOP_THRESHOLD_PX,
  mergeArchivedHistoryPages,
  prependArchivedMessagesToLiveThread,
  shouldLoadOlderMainChatHistory,
} from "@/components/copilot/main-chat-history-pagination";

describe("main chat history pagination helpers", () => {
  it("merges archived pages by message id and keeps older messages before newer ones", () => {
    const merged = mergeArchivedHistoryPages(
      [
        { id: "msg_1", role: "user", content: "older-1" },
        { id: "msg_2", role: "assistant", content: "older-2" },
      ],
      [
        { id: "msg_2", role: "assistant", content: "duplicate-older-2" },
        { id: "msg_3", role: "user", content: "newer-1" },
      ],
    );

    expect(merged.map((message) => message.id)).toEqual(["msg_1", "msg_2", "msg_3"]);
    expect(merged[1]?.content).toBe("older-2");
  });

  it("prepends archived history into the live thread without duplicating existing messages", () => {
    const merged = prependArchivedMessagesToLiveThread(
      [
        { id: "msg_1", role: "user", content: "older-1" },
        { id: "msg_2", role: "assistant", content: "older-2" },
      ],
      [
        { id: "msg_2", role: "assistant", content: "duplicate-older-2" },
        { id: "msg_3", role: "user", content: "live-1" },
      ],
    );

    expect(merged.map((message) => message.id)).toEqual(["msg_1", "msg_2", "msg_3"]);
    expect(merged[2]?.content).toBe("live-1");
  });

  it("only loads older history when the chat scroller is near the top and actually scrollable", () => {
    expect(
      shouldLoadOlderMainChatHistory({
        clientHeight: 400,
        scrollHeight: 400,
        scrollTop: 0,
      } as HTMLElement),
    ).toBe(false);

    expect(
      shouldLoadOlderMainChatHistory({
        clientHeight: 400,
        scrollHeight: 900,
        scrollTop: MAIN_CHAT_HISTORY_TOP_THRESHOLD_PX + 1,
      } as HTMLElement),
    ).toBe(false);

    expect(
      shouldLoadOlderMainChatHistory({
        clientHeight: 400,
        scrollHeight: 900,
        scrollTop: MAIN_CHAT_HISTORY_TOP_THRESHOLD_PX,
      } as HTMLElement),
    ).toBe(true);
  });
});
