import { describe, expect, it } from "vitest";

import {
  readLoginEmailPrefill,
  readPostLoginPath,
} from "../../src/auth/auth-route-params";

describe("auth route params", () => {
  it("prefers explicit email and falls back to Teams login hint", () => {
    expect(
      readLoginEmailPrefill(
        new URLSearchParams({
          email: "explicit@keeya.example.com",
          teams_login_hint: "hint@keeya.example.com",
        }),
      ),
    ).toBe("explicit@keeya.example.com");

    expect(
      readLoginEmailPrefill(
        new URLSearchParams({
          teams_login_hint: "hint@keeya.example.com",
        }),
      ),
    ).toBe("hint@keeya.example.com");
  });

  it("accepts only safe in-app next paths for login redirects", () => {
    expect(
      readPostLoginPath(
        new URLSearchParams({
          next: "/teams/tasks?teams_host=1&teams_login_hint=member%40keeya.example.com",
        }),
      ),
    ).toBe("/teams/tasks?teams_host=1&teams_login_hint=member%40keeya.example.com");

    expect(
      readPostLoginPath(
        new URLSearchParams({
          next: "https://evil.example.com",
        }),
      ),
    ).toBe("/app");

    expect(
      readPostLoginPath(
        new URLSearchParams({
          next: "//evil.example.com",
        }),
      ),
    ).toBe("/app");
  });
});
