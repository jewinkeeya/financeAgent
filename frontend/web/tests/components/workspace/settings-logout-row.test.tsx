import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { SettingsLogoutRow } from "../../../src/components/workspace/settings-logout-row";

describe("settings logout row", () => {
  it("renders the logout action as a full-width left-aligned settings row", () => {
    const markup = renderToStaticMarkup(
      createElement(SettingsLogoutRow, {
        label: "Log Out",
        onClick: () => undefined,
      }),
    );

    expect(markup).toContain("border-t border-[color:var(--line)]");
    expect(markup).toContain("w-full justify-start gap-3");
    expect(markup).toContain("text-left");
    expect(markup).toContain("border-rose-200");
    expect(markup).toContain("viewBox=\"0 0 24 24\"");
  });
});
