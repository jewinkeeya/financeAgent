import { describe, expect, it } from "vitest";

import { getCompanySetupError, isCompanySetupComplete } from "../../src/lib/auth-onboarding";

describe("company setup validation", () => {
  it("requires a name, a business code, and a scale code", () => {
    expect(
      isCompanySetupComplete({
        companyName: "ALL",
        companyScaleCode: "10_50",
        mainBusinessCode: "software_services",
      }),
    ).toBe(true);

    expect(
      getCompanySetupError({
        companyName: "ALL",
        companyScaleCode: "10_50",
        mainBusinessCode: "",
      }),
    ).toBe("Main business is required.");
  });
});
