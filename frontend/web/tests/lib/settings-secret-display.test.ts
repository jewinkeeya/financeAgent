import { describe, expect, it } from "vitest";

import { TEAMS_SECRET_MASK_LENGTH, buildMaskedTeamsSecretValue } from "../../src/lib/settings-secret-display";

describe("settings secret display", () => {
  it("uses a fixed-length Teams secret mask and preserves the last four characters", () => {
    const masked = buildMaskedTeamsSecretValue("7890");

    expect(masked).not.toBeNull();
    expect(masked?.endsWith("7890")).toBe(true);
    expect(masked?.length).toBe(TEAMS_SECRET_MASK_LENGTH);
  });
});
