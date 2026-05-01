import { describe, expect, it } from "vitest";

import {
  dequeueQueuedChatSubmission,
  enqueueQueuedChatSubmission,
  removeQueuedChatSubmission,
  shouldDispatchQueuedChatSubmission,
  type QueuedChatSubmission,
} from "@/components/copilot/chat-submission-queue";

const firstQueuedSubmission: QueuedChatSubmission = {
  displayText: "first follow up",
  id: "queued-1",
  submitText: "first follow up",
};

const secondQueuedSubmission: QueuedChatSubmission = {
  displayText: "second follow up",
  id: "queued-2",
  submitText: "second follow up",
};

describe("chat submission queue helpers", () => {
  it("appends newly queued submissions at the tail", () => {
    expect(
      enqueueQueuedChatSubmission([firstQueuedSubmission], secondQueuedSubmission),
    ).toEqual([firstQueuedSubmission, secondQueuedSubmission]);
  });

  it("removes the requested queued submission without disturbing order", () => {
    expect(
      removeQueuedChatSubmission(
        [firstQueuedSubmission, secondQueuedSubmission],
        firstQueuedSubmission.id,
      ),
    ).toEqual([secondQueuedSubmission]);
  });

  it("dequeues the head submission in FIFO order", () => {
    expect(
      dequeueQueuedChatSubmission([firstQueuedSubmission, secondQueuedSubmission]),
    ).toEqual({
      nextSubmission: firstQueuedSubmission,
      remainingQueue: [secondQueuedSubmission],
    });
  });

  it("only flushes the queue after a running request settles", () => {
    expect(shouldDispatchQueuedChatSubmission(true, false, 1)).toBe(true);
    expect(shouldDispatchQueuedChatSubmission(true, true, 1)).toBe(false);
    expect(shouldDispatchQueuedChatSubmission(false, false, 1)).toBe(false);
    expect(shouldDispatchQueuedChatSubmission(true, false, 0)).toBe(false);
  });
});
