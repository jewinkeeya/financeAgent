import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { SettingsStatusPanel } from "../../../src/components/workspace/settings-page-shell";

describe("settings status panel", () => {
  it("renders a shared retry treatment for recoverable section failures", () => {
    const markup = renderToStaticMarkup(
      createElement(SettingsStatusPanel, {
        actionLabel: "Retry",
        message: "Unable to load company settings.",
        onAction: () => undefined,
      }),
    );

    expect(markup).toContain("border border-rose-200 bg-rose-50/70");
    expect(markup).toContain("Unable to load company settings.");
    expect(markup).toContain("Retry");
    expect(markup).toContain("border border-line bg-panel");
  });
});
