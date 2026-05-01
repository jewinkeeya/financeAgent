import { describe, expect, it } from "vitest";

import { settingsIconNames } from "../../../src/components/workspace/settings-iconography";

describe("settings iconography", () => {
  it("uses Iconify lucide glyphs for the settings page", () => {
    expect(settingsIconNames.page).toBe("lucide:settings-2");
    expect(settingsIconNames.personalAccount).toBe("lucide:user-2");
    expect(settingsIconNames.companyInformation).toBe("lucide:building-2");
    expect(settingsIconNames.chevronDown).toBe("lucide:chevron-down");
    expect(settingsIconNames.chevronRight).toBe("lucide:chevron-right");
    expect(settingsIconNames.memberManagement).toBe("lucide:users");
    expect(settingsIconNames.language).toBe("lucide:globe-2");
    expect(settingsIconNames.edit).toBe("lucide:edit");
    expect(settingsIconNames.selectedLanguage).toBe("lucide:check-circle-2");
    expect(settingsIconNames.logout).toBe("lucide:log-out");
  });
});
