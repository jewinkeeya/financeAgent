import { describe, expect, it } from "vitest";

import {
  buildBankAccountRequest,
  createBankAccountDraft,
  createEmptyBankAccountDraft,
  isBankAccountDraftSubmittable,
} from "@/lib/bank-account-settings-form";

describe("bank account settings form helpers", () => {
  it("creates empty and existing drafts with stable defaults", () => {
    expect(createEmptyBankAccountDraft()).toEqual({
      country_code: "FR",
      display_name: "",
      enterprise_type: "",
    });

    expect(
      createBankAccountDraft({
        country_code: "fr",
        display_name: "BNP Main",
        enterprise_type: "petite",
      }),
    ).toEqual({
      country_code: "FR",
      display_name: "BNP Main",
      enterprise_type: "petite",
    });
  });

  it("normalizes requests and allows clearing enterprise_type", () => {
    expect(
      buildBankAccountRequest({
        country_code: " fr ",
        display_name: "  BNP Main  ",
        enterprise_type: "",
      }),
    ).toEqual({
      country_code: "FR",
      display_name: "BNP Main",
      enterprise_type: null,
    });
  });

  it("marks drafts submittable only when required fields are present", () => {
    expect(
      isBankAccountDraftSubmittable({
        country_code: "FR",
        display_name: "BNP Main",
        enterprise_type: "",
      }),
    ).toBe(true);
    expect(
      isBankAccountDraftSubmittable({
        country_code: " ",
        display_name: "BNP Main",
        enterprise_type: "",
      }),
    ).toBe(false);
  });
});
