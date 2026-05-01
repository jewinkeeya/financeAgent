import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("company settings page source contract", () => {
  it("loads company and team sections independently behind the management gate", () => {
    const source = readProjectFile("src/app/app/settings/company/page.tsx");

    expect(source).toContain("canManageCompanySettings");
    expect(source).toContain("loadCompanySection");
    expect(source).toContain("loadTeamSection");
    expect(source).toContain("fetchCompanyProfile");
    expect(source).toContain("fetchTeamSettings");
    expect(source).not.toContain("window.location.reload()");
  });

  it("keeps a summary-first team integration card and manual resync on the company page for managers", () => {
    const source = readProjectFile("src/app/app/settings/company/page.tsx");

    // 中文注释：company 页这次改动的核心不是“换个按钮位置”，
    // 而是把 Teams 区收敛成摘要展示 + 抽屉编辑 + 同卡同步动作。
    // 这些 source contract 用来防止页面回退成内嵌表单或再次把 resync 丢回成员卡。
    expect(source).toContain("fetchTeamBindingDiagnostics");
    expect(source).toContain("TeamsIntegrationDrawer");
    expect(source).toContain("resyncTeamMembers");
    expect(source).toContain("copy.teamIntegration.edit");
    expect(source).toContain("copy.teamIntegration.resyncMembers");
    expect(source).toContain("copy.teamIntegration.storedSecurely");
    expect(source).toContain("copy.teamIntegration.notConfigured");
    expect(source).toContain("buildMaskedTeamsSecretValue");
    expect(source).not.toContain('id="teams-client-secret"');
    expect(source).not.toContain("SettingsSecretInput");
  });

  it("allows managers to open a manual member creation drawer from member management", () => {
    const source = readProjectFile("src/app/app/settings/company/page.tsx");
    const memberSectionSource = readProjectFile("src/components/workspace/member-management-section.tsx");

    expect(source).toContain("createTeamMember");
    expect(source).toContain("openManualMemberDrawer");
    expect(source).toContain("onAddMember={openManualMemberDrawer}");
    expect(source).toContain("mode={memberDrawerMode}");
    expect(memberSectionSource).toContain("copy.memberManagement.addMember");
  });

  it("exposes a dedicated navigation entry from company settings to the PCG catalog page", () => {
    const source = readProjectFile("src/app/app/settings/company/page.tsx");

    expect(source).toContain("/app/settings/pcg");
  });

  it("adds a dedicated navigation entry from company settings to the accounting profile page", () => {
    const source = readProjectFile("src/app/app/settings/company/page.tsx");

    expect(source).toContain("canEditAccountingProfile");
    expect(source).toContain("hasAccountingProfileAccess");
    expect(source).toContain("/app/settings/accounting-profile");
  });

  it("adds a dedicated navigation entry from company settings to the rules management page", () => {
    const source = readProjectFile("src/app/app/settings/company/page.tsx");

    expect(source).toContain("hasRulesManagementAccess");
    expect(source).toContain("/app/settings/rules");
    expect(source).toContain('t("rulesPage.entryTitle")');
  });

  it("adds a dedicated navigation entry from company settings to the bank account settings page", () => {
    const source = readProjectFile("src/app/app/settings/company/page.tsx");

    expect(source).toContain("/app/settings/bank-accounts");
  });

  it("derives the personal account card from auth context instead of the company profile payload", () => {
    const source = readProjectFile("src/app/app/settings/company/page.tsx");

    expect(source).toContain("buildPersonalAccountView");
    expect(source).toContain("activation_invite_code");
    expect(source).toContain("setLocalePreference(locale)");
    expect(source).not.toContain("label={copy.companyInformation.language}");
    expect(source).not.toContain("companySettings.personal_account");
    expect(source).not.toContain("companyProfile.personal_account");
  });

  it("does not repeat the global settings eyebrow above the company page title", () => {
    const source = readProjectFile("src/app/app/settings/company/page.tsx");

    // 中文注释：P13 主标题已经直接写成 Company settings，
    // 顶部不应再把全局 Settings 作为 eyebrow 传给 settings shell，避免标题层级重复。
    expect(source).not.toContain("eyebrow={copy.page.title}");
  });
});
