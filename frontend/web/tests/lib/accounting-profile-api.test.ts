import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import type { AuthSessionContext } from "@keeya/contracts";

import { canEditAccountingProfile } from "@/lib/accounting-profile-api";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("accounting profile api", () => {
  it("uses a dedicated settings resource helper for accounting profile snapshots", () => {
    const source = readProjectFile("src/lib/accounting-profile-api.ts");

    expect(source).toContain("fetchAccountingProfile");
    expect(source).toContain("updateAccountingProfile");
    expect(source).toContain('"/settings/accounting-profile"');
    expect(source).toContain("createAccountingProfileDraft");
    expect(source).toContain("buildAccountingProfileRequest");
    expect(source).toContain("normalizeAccountingProfileIndustryType");
    expect(source).toContain("industry_type_raw");
    expect(source).toContain("industry_type_canonical");
    expect(source).toContain("template_route_enterprise_type");
    expect(source).not.toContain("INDUSTRY_TYPES");
  });

  it("allows finance and management contexts to operate the accounting profile", () => {
    // 中文注释：会计画像不再看旧 permission package，而是直接复用正式 action。
    expect(canEditAccountingProfile(buildAuthContext("employee", []))).toBe(false);
    expect(canEditAccountingProfile(buildAuthContext("finance", ["memory.rule_write"]))).toBe(true);
    expect(canEditAccountingProfile(buildAuthContext("owner", ["team.manage"]))).toBe(true);
  });
});

function buildAuthContext(
  role: AuthSessionContext["actor"]["role"],
  allowedActions: AuthSessionContext["permissions"]["allowed_actions"],
): AuthSessionContext {
  return {
    actor: {
      id: "user_test",
      role,
      type: "user",
    },
    company: {
      id: "company_demo",
      name: "Demo Company",
    },
    permissions: {
      allowed_actions: allowedActions,
      data_scope: "self_only",
      llm_view_scope: "summary_only",
      masking_policy: "partial_mask",
    },
    session: {
      id: {
        channel: "desktop",
        namespace: "local",
        opaque_id: "test-session",
        raw: "web:desktop:test-session",
        subject: "user_test",
      },
      channel: "desktop",
      request_source: "page_action",
      share_scope: null,
    },
    user: {
      email: "member@example.com",
      id: "user_test",
      name: "Member",
    },
  };
}
