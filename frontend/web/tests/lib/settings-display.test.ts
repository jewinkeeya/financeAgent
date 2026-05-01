import { describe, expect, it } from "vitest";

import { buildSettingsDisplay } from "../../src/lib/settings-display";

describe("settings display model", () => {
  it("translates the visible settings labels and option sets through the provided translator", () => {
    const t = (key: string, values?: Record<string, unknown>) => {
      if (key === "options.locale.en-US") {
        return "English";
      }
      if (key === "options.locale.fr-FR") {
        return "Français";
      }
      return values ? `${key}:${JSON.stringify(values)}` : key;
    };

    const display = buildSettingsDisplay(t);

    expect(display.page.title).toBe("page.title");
    expect(display.page.description).toBe("page.description");
    expect(display.common.close).toBe("common.close");
    expect(display.personalAccount.title).toBe("personalAccount.title");
    expect(display.companyInformation.sectionTitle).toBe("companyInformation.sectionTitle");
    expect(display.companyDrawer.selectCompanySize).toBe("companyDrawer.selectCompanySize");
    expect(display.memberManagement.addMember).toBe("memberManagement.addMember");
    expect(display.memberManagement.sourceLabel).toBe("memberManagement.sourceLabel");
    expect(display.teamDrawer.createTitle).toBe("teamDrawer.createTitle");
    expect(display.teamDrawer.email).toBe("teamDrawer.email");
    expect(display.teamDrawer.name).toBe("teamDrawer.name");
    expect(display.options.locale.map((option) => option.label)).toEqual(["English", "Français"]);
    // 中文注释：成员治理抽屉只允许客户侧四个正式角色；
    // system / external_reviewer 属于内部或分享身份，不应进入普通团队成员编辑。
    expect(display.options.role.map((option) => option.value)).toEqual([
      "owner",
      "finance",
      "employee",
      "department_head",
    ]);
  });
});
