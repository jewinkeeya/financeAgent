import { describe, expect, it } from "vitest";

import { buildMainChatQuickActions } from "../../../src/components/copilot/main-chat-quick-actions";

describe("main chat quick actions", () => {
  it("maps stable view model suggestions into composer quick actions", () => {
    const actions = buildMainChatQuickActions([
      {
        href: "/app/artifacts/reports",
        label: "Reports",
        message: "Open the latest report.",
      },
    ]);

    expect(actions).toEqual([
      {
        isLoading: false,
        message: "Open the latest report.",
        title: "Reports",
      },
    ]);
  });
});
