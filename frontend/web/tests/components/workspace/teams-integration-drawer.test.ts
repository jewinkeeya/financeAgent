import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

describe("teams integration drawer", () => {
  it("uses a drawer-based editing flow with a masked secret preview and opt-in replacement input", () => {
    const source = readFileSync(
      `${projectRoot}src/components/workspace/teams-integration-drawer.tsx`,
      "utf8",
    );

    // 中文注释：这个契约专门防止后续把已保存 secret 回退成页内明文输入框，
    // 或者再次做成“查看旧 secret”的错误交互。
    expect(source).toContain("SettingsDrawer");
    expect(source).toContain("SettingsSecretInput");
    expect(source).toContain("useState");
    expect(source).toContain("replacingSecret");
    expect(source).toContain("maskedSecretValue");
    expect(source).toContain("copy.teamIntegration.keepCurrentSecret");
    expect(source).toContain("readOnly");
    expect(source).toContain("copy.teamIntegration.editTitle");
    expect(source).toContain("copy.teamIntegration.secretHint");
    expect(source).toContain("copy.teamIntegration.secretReplaceLabel");
    expect(source).toContain("copy.teamIntegration.save");
  });
});
