import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readJson(path: string) {
  return JSON.parse(readFileSync(`${projectRoot}${path}`, "utf8")) as Record<string, unknown>;
}

describe("web SPA runtime contract", () => {
  it("builds as a Vite React SPA without a Next runtime", () => {
    const packageJson = readJson("package.json") as {
      dependencies?: Record<string, string>;
      devDependencies?: Record<string, string>;
      scripts?: Record<string, string>;
    };

    // Web 仍然是纯 Vite SPA，只是脚本现在显式绑定了 mode，
    // 避免开发、SIT、生产环境继续依赖隐式默认值。
    expect(packageJson.scripts?.dev).toBe("vite --host 0.0.0.0 --mode development");
    expect(packageJson.scripts?.build).toBe("vite build --mode production");
    expect(packageJson.scripts?.start).toBeUndefined();
    expect(packageJson.dependencies).not.toHaveProperty("next");
    expect(packageJson.dependencies).not.toHaveProperty("next-intl");
    expect(packageJson.dependencies).toHaveProperty("react-router-dom");
    expect(packageJson.devDependencies).toHaveProperty("@vitejs/plugin-react");
    expect(packageJson.devDependencies).toHaveProperty("vite");
    expect(existsSync(`${projectRoot}next.config.ts`)).toBe(false);
    expect(existsSync(`${projectRoot}index.html`)).toBe(true);
    expect(existsSync(`${projectRoot}src/main.tsx`)).toBe(true);
  });

  it("does not ship Next API routes or server-only imports in src", () => {
    const forbiddenFiles = [
      "src/app/api/public/demo-company-activations/route.ts",
      "src/app/api/public/demo-sessions/email-code/route.ts",
      "src/app/api/settings/[...path]/route.ts",
      "src/app/api/workspace/context/route.ts",
      "src/i18n/request.ts",
      "src/lib/auth-bff.ts",
      "src/lib/backend-api-proxy.ts",
    ];

    for (const file of forbiddenFiles) {
      expect(existsSync(`${projectRoot}${file}`), file).toBe(false);
    }

    const tsconfig = readFileSync(`${projectRoot}tsconfig.json`, "utf8");
    expect(tsconfig).not.toContain('"plugins": [{ "name": "next" }]');
  });
});
