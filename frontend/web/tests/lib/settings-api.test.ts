import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("settings api", () => {
  it("exposes a team integration save endpoint for tenant credentials", () => {
    const source = readProjectFile("src/lib/settings-api.ts");

    expect(source).toContain("saveTeamIntegration");
    expect(source).toContain('"/settings/team/integration"');
    expect(source).toContain("teams_tenant_id");
    expect(source).toContain("client_id");
    expect(source).toContain("client_secret");
    expect(source).toContain("integration_ready");
    expect(source).toContain("integration_block_reason");
  });

  it("uses the dedicated company profile resource without page-only payload fields", () => {
    const source = readProjectFile("src/lib/settings-api.ts");

    expect(source).toContain("fetchCompanyProfile");
    expect(source).toContain("updateCompanyProfile");
    expect(source).toContain('"/company/profile"');
    expect(source).toContain("company_scale_code");
    expect(source).toContain("main_business_code");
    expect(source).toContain("default_locale");
    expect(source).not.toContain('"/settings/company"');
    expect(source).not.toContain("personal_account");
    expect(source).not.toContain("locale_options");
    expect(source).not.toContain("fetchWorkspaceContext");
    expect(source).not.toContain("WorkspaceContextSnapshot");
  });

  it("sends only canonical role when updating a team member", () => {
    const source = readProjectFile("src/lib/settings-api.ts");

    expect(source).toContain("updateTeamMember");
    expect(source).toContain("encodeURIComponent(memberId)");
    expect(source).toContain("role?: TeamMemberRole | null");
    expect(source).toContain("role: member.role");
    expect(source).toContain("role: patch.role ?? member.role");
    // 中文注释：成员权限展示必须回到四个客户侧 canonical role，
    // 不允许 settings API 继续把已废弃的 permission package 暴露给前端。
    expect(source).toContain("role: TeamMemberRole");
    expect(source).not.toContain("binding_status?: BindingStatus | null");
    expect(source).not.toContain("binding_status: member.binding_status");
    expect(source).not.toContain("binding_status: patch.binding_status");
    expect(source).not.toContain("permissionPackageOptions");
    expect(source).not.toContain("getPermissionPackageLabel");
    expect(source).not.toMatch(/export type TeamMemberUpdateRequest = \{[\s\S]*?permission_packages:/);
    expect(source).not.toContain("permission_packages: member.permission_packages.slice()");
    expect(source).not.toContain("permission_packages: patch.permission_packages");
  });

  it("exposes a manual team member creation endpoint with canonical role payload", () => {
    const source = readProjectFile("src/lib/settings-api.ts");

    expect(source).toContain("TeamMemberCreateRequest");
    expect(source).toContain("createTeamMember");
    expect(source).toContain('"/settings/team/members"');
    expect(source).toContain("name: string");
    expect(source).toContain("email: string");
    expect(source).toContain("role: TeamMemberRole");
    expect(source).toContain("method: \"POST\"");
  });
});
