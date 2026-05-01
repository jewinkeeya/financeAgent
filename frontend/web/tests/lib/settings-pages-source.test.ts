import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("settings page shell source contract", () => {
  it("keeps the company settings shell mounted and makes locale preference local-first", () => {
    const source = readProjectFile("src/app/app/settings/company/page.tsx");

    expect(source).toContain("SettingsPageShell");
    expect(source).toContain("SettingsStatusPanel");
    expect(source).toContain("SettingsSectionAction");
    expect(source).toContain("setLocalePreference(locale)");
    expect(source).toContain("const displayedCompanyLocale = locale;");
    expect(source).not.toContain("window.location.reload()");
    expect(source).not.toContain("if (!companyProfile)");
  });

  it("keeps the settings app directory limited to active pages", () => {
    // 中文注释：设置区源码目录用等值清单守护，避免测试里继续保留已移除页面的样例字符串。
    expect(readdirSync(`${projectRoot}src/app/app/settings`).sort()).toEqual([
      "accounting-profile",
      "bank-accounts",
      "company",
      "pcg",
      "rules",
    ]);
  });

  it("edits only the four customer-facing roles in the team member drawer", () => {
    const source = readProjectFile("src/components/workspace/team-member-drawer.tsx");

    // 中文注释：成员编辑抽屉只维护 customer-facing role，
    // Teams binding 状态继续由同步和诊断页负责，不能再出现在普通编辑流里。
    expect(source).toContain("copy.teamDrawer.role");
    expect(source).toContain("copy.options.role.map");
    expect(source).toContain("role: option.value");
    expect(source).not.toContain("subtitle={copy.memberManagement.sectionTitle}");
    expect(source).not.toContain("copy.teamDrawer.bindingStatus");
    expect(source).not.toContain("copy.options.bindingStatus.map");
    expect(source).not.toContain("draft.binding_status");
    expect(source).not.toContain("member.binding_status");
    expect(source).not.toContain("copy.teamDrawer.pendingNote");
    expect(source).not.toContain("copy.teamDrawer.boundNote");
    expect(source).not.toContain("member.permission_packages.map");
    expect(source).not.toContain("permission_packages: next");
  });

  it("shows canonical role information in the member management section", () => {
    const source = readProjectFile("src/components/workspace/member-management-section.tsx");

    // 中文注释：成员列表主行只暴露数据库正式 role 枚举和统一编辑入口；
    // binding 状态仍可在抽屉中维护，但不能再占用列表行造成 Bound/Pending 与 role 双重徽标噪音。
    expect(source).toContain("copy.memberManagement.role");
    expect(source).toContain("{copy.memberManagement.role}: {member.role}");
    expect(source).toContain("copy.memberManagement.actionBound");
    expect(source).toContain("className=\"grid items-center gap-4 py-4 sm:grid-cols-[minmax(0,1fr)_auto]\"");
    expect(source).toContain("sm:grid-cols-[minmax(0,1fr)_auto]");
    expect(source).toContain("className=\"flex items-center justify-end\"");
    expect(source).toContain("className=\"divide-y divide-[color:var(--line)]\"");
    expect(source).toContain("className=\"min-h-8 rounded-full px-3 text-xs\"");
    expect(source).not.toContain("className=\"mt-5 divide-y divide-[color:var(--line)]\"");
    expect(source).not.toContain("className=\"mt-3 divide-y divide-[color:var(--line)]\"");
    expect(source).not.toContain("className=\"mt-3 min-h");
    expect(source).not.toContain("getBindingLabel");
    expect(source).not.toContain("getMemberActionLabel");
    expect(source).not.toContain("getRoleLabel(copy, member.role)");
    expect(source).not.toContain("uppercase tracking");
    expect(source).not.toContain("copy.memberManagement.actionPending");
    expect(source).not.toContain("copy.options.bindingStatus");
    expect(source).not.toContain("member.permission_packages.map");
  });

  it("keeps member resync blocked when Teams secret storage is unavailable", () => {
    const source = readProjectFile("src/components/workspace/member-management-section.tsx");

    expect(source).toContain("integration_ready");
    expect(source).toContain("integration_block_reason");
  });

  it("uses a shared secret input with auto-hide timing for teams secrets", () => {
    const source = readProjectFile("src/components/workspace/settings-secret-input.tsx");

    expect(source).toContain("setTimeout");
    expect(source).toContain("3000");
    expect(source).toContain("copy.teamIntegration.showSecret");
    expect(source).toContain("copy.teamIntegration.hideSecret");
  });
});
