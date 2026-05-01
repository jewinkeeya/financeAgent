import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  TASK_INBOX_BADGE_REFRESH_INTERVAL_MS,
  TASK_INBOX_PAGE_REFRESH_INTERVAL_MS,
  startTaskInboxAutoRefresh,
} from "../../src/lib/task-inbox-auto-refresh";

type Listener = EventListenerOrEventListenerObject;

class FakeEventTarget {
  private readonly listeners = new Map<string, Set<Listener>>();

  addEventListener(type: string, listener: Listener) {
    const listeners = this.listeners.get(type) ?? new Set<Listener>();
    listeners.add(listener);
    this.listeners.set(type, listeners);
  }

  removeEventListener(type: string, listener: Listener) {
    this.listeners.get(type)?.delete(listener);
  }

  dispatch(type: string) {
    const event = new Event(type);
    this.listeners.get(type)?.forEach((listener) => {
      if (typeof listener === "function") {
        listener(event);
        return;
      }
      listener.handleEvent(event);
    });
  }
}

class FakeDocument extends FakeEventTarget {
  visibilityState: DocumentVisibilityState = "visible";
}

class FakeWindow extends FakeEventTarget {
  clearInterval = clearInterval;
  setInterval = setInterval;
}

describe("task inbox auto refresh", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("exports distinct polling intervals for the active queue and shell badge", () => {
    expect(TASK_INBOX_PAGE_REFRESH_INTERVAL_MS).toBe(10_000);
    expect(TASK_INBOX_BADGE_REFRESH_INTERVAL_MS).toBe(30_000);
  });

  it("refreshes visible pages on an interval and stops cleanly", () => {
    const documentRef = new FakeDocument();
    const windowRef = new FakeWindow();
    const onRefresh = vi.fn();

    const stop = startTaskInboxAutoRefresh({
      documentRef,
      intervalMs: TASK_INBOX_PAGE_REFRESH_INTERVAL_MS,
      onRefresh,
      windowRef,
    });

    expect(onRefresh).not.toHaveBeenCalled();
    vi.advanceTimersByTime(TASK_INBOX_PAGE_REFRESH_INTERVAL_MS);
    expect(onRefresh).toHaveBeenCalledTimes(1);

    stop();
    vi.advanceTimersByTime(TASK_INBOX_PAGE_REFRESH_INTERVAL_MS);
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it("pauses while hidden and refreshes immediately when the page becomes visible again", () => {
    const documentRef = new FakeDocument();
    const windowRef = new FakeWindow();
    const onRefresh = vi.fn();

    startTaskInboxAutoRefresh({
      documentRef,
      intervalMs: TASK_INBOX_BADGE_REFRESH_INTERVAL_MS,
      onRefresh,
      windowRef,
    });

    documentRef.visibilityState = "hidden";
    documentRef.dispatch("visibilitychange");
    vi.advanceTimersByTime(TASK_INBOX_BADGE_REFRESH_INTERVAL_MS * 2);
    expect(onRefresh).not.toHaveBeenCalled();

    documentRef.visibilityState = "visible";
    documentRef.dispatch("visibilitychange");
    expect(onRefresh).toHaveBeenCalledTimes(1);

    vi.advanceTimersByTime(TASK_INBOX_BADGE_REFRESH_INTERVAL_MS);
    expect(onRefresh).toHaveBeenCalledTimes(2);
  });

  it("refreshes on focus only when the document is visible", () => {
    const documentRef = new FakeDocument();
    const windowRef = new FakeWindow();
    const onRefresh = vi.fn();

    startTaskInboxAutoRefresh({
      documentRef,
      intervalMs: TASK_INBOX_PAGE_REFRESH_INTERVAL_MS,
      onRefresh,
      windowRef,
    });

    documentRef.visibilityState = "hidden";
    windowRef.dispatch("focus");
    expect(onRefresh).not.toHaveBeenCalled();

    documentRef.visibilityState = "visible";
    windowRef.dispatch("focus");
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it("keeps polling after a refresh callback throws", () => {
    const documentRef = new FakeDocument();
    const windowRef = new FakeWindow();
    const onRefresh = vi.fn(() => {
      throw new Error("refresh failed");
    });

    startTaskInboxAutoRefresh({
      documentRef,
      intervalMs: TASK_INBOX_PAGE_REFRESH_INTERVAL_MS,
      onRefresh,
      windowRef,
    });

    expect(() => windowRef.dispatch("focus")).not.toThrow();
    expect(onRefresh).toHaveBeenCalledTimes(1);

    vi.advanceTimersByTime(TASK_INBOX_PAGE_REFRESH_INTERVAL_MS);
    expect(onRefresh).toHaveBeenCalledTimes(2);
  });
});
