import { describe, expect, it } from "vitest";

import {
  resolveComposerTextareaAutosizeStyle,
  shouldDeferEnterToIme,
} from "@/components/copilot/composer-ime-guard";

describe("shouldDeferEnterToIme", () => {
  it("returns true while native composition is active", () => {
    expect(
      shouldDeferEnterToIme(
        {
          isComposing: true,
          key: "Enter",
        },
        false,
      ),
    ).toBe(true);
  });

  it("returns true when local composition state is still active", () => {
    expect(
      shouldDeferEnterToIme(
        {
          isComposing: false,
          key: "Enter",
        },
        true,
      ),
    ).toBe(true);
  });

  it("returns true for the legacy IME key code fallback", () => {
    expect(
      shouldDeferEnterToIme(
        {
          key: "Enter",
          keyCode: 229,
        },
        false,
      ),
    ).toBe(true);

    expect(
      shouldDeferEnterToIme(
        {
          key: "Enter",
          which: 229,
        },
        false,
      ),
    ).toBe(true);
  });

  it("returns false for a normal Enter after composition settles", () => {
    expect(
      shouldDeferEnterToIme(
        {
          isComposing: false,
          key: "Enter",
          keyCode: 13,
        },
        false,
      ),
    ).toBe(false);
  });

  it("returns false for non-Enter keys", () => {
    expect(
      shouldDeferEnterToIme(
        {
          isComposing: true,
          key: "a",
          keyCode: 229,
        },
        true,
      ),
    ).toBe(false);
  });
});

describe("resolveComposerTextareaAutosizeStyle", () => {
  it("keeps visible input height below the ten-line cap", () => {
    expect(
      resolveComposerTextareaAutosizeStyle({
        lineHeightPx: 21,
        paddingBottomPx: 8,
        paddingTopPx: 8,
        scrollHeight: 180,
      }),
    ).toEqual({
      heightPx: 180,
      maxHeightPx: 226,
      overflowY: "hidden",
    });
  });

  it("caps long composer text at ten visible rows before scrolling", () => {
    expect(
      resolveComposerTextareaAutosizeStyle({
        lineHeightPx: 21,
        paddingBottomPx: 8,
        paddingTopPx: 8,
        scrollHeight: 300,
      }),
    ).toEqual({
      heightPx: 226,
      maxHeightPx: 226,
      overflowY: "auto",
    });
  });
});
