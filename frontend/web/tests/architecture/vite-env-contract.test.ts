import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import type { UserConfig } from "vite";

import { describe, expect, it } from "vitest";

import viteConfig from "../../vite.config";

const webRoot = fileURLToPath(new URL("../../", import.meta.url));
const workspaceRoot = fileURLToPath(new URL("../../../", import.meta.url));

function readEnvFile(path: string) {
  return readFileSync(`${webRoot}${path}`, "utf8");
}

function readJsonFile<T>(path: string) {
  return JSON.parse(readFileSync(path, "utf8")) as T;
}

function readWorkspaceFile(path: string) {
  return readFileSync(`${workspaceRoot}${path}`, "utf8");
}

async function resolveDevelopmentViteConfig(): Promise<UserConfig> {
  // 中文注释：本测试直接解析真实 Vite 配置，而不是只扫源码字符串；这样能守住
  // 本地 Teams tunnel 的实际代理表，避免 Bot Framework 请求再次被 Vite fallback
  // 当成 React 页面返回 HTML。
  if (typeof viteConfig === "function") {
    return await viteConfig({
      command: "serve",
      isPreview: false,
      isSsrBuild: false,
      mode: "development",
    });
  }

  return await viteConfig;
}

describe("vite env contract", () => {
  it("ships the standard env files for the web app", () => {
    // 这里直接把前端配置入口固定到 Vite 的常规约定，
    // 防止项目继续停留在“代码要求必须配置，但仓库里没有任何 `.env*` 文件入口”的半成品状态。
    expect(existsSync(`${webRoot}.env`)).toBe(true);
    expect(existsSync(`${webRoot}.env.development`)).toBe(true);
    expect(existsSync(`${webRoot}.env.sit`)).toBe(true);
    expect(existsSync(`${webRoot}.env.production`)).toBe(true);
    expect(existsSync(`${webRoot}.env.example`)).toBe(false);
  });

  it("documents finance api routing through env variables instead of hardcoded code defaults", () => {
    // gateway 前缀和代理目标应该写在环境配置里，而不是重新写回 TS 源码。
    // 这条 contract 守护的是“项目能直接找到配置入口”，不是限制具体环境一定只能取某个固定值。
    const sharedEnv = readEnvFile(".env");
    const developmentEnv = readEnvFile(".env.development");

    expect(sharedEnv).toContain("VITE_KEEYA_API_GATEWAY_PREFIX=");
    expect(sharedEnv).toContain("VITE_KEEYA_API_PROXY_TARGET=");
    expect(developmentEnv).toContain("VITE_KEEYA_API_GATEWAY_PREFIX=");
  });

  it("exposes standard vite mode scripts for local, sit, and production flows", () => {
    // 环境配置既然已经回到 `.env.development/.env.sit/.env.production`，
    // 启动和打包脚本也必须显式走对应的 Vite mode，避免使用者仍然记忆一套隐式约定。
    const webPackage = readJsonFile<{ scripts: Record<string, string> }>(`${webRoot}package.json`);
    const workspacePackage = readJsonFile<{ scripts: Record<string, string> }>(`${workspaceRoot}package.json`);

    expect(webPackage.scripts.dev).toBe("vite --host 0.0.0.0 --mode development");
    expect(webPackage.scripts["dev:sit"]).toBe("vite --host 0.0.0.0 --mode sit");
    expect(webPackage.scripts["build:development"]).toBe("vite build --mode development");
    expect(webPackage.scripts["build:sit"]).toBe("vite build --mode sit");
    expect(webPackage.scripts["build:production"]).toBe("vite build --mode production");
    expect(webPackage.scripts["preview:development"]).toBe("vite preview --host 0.0.0.0 --mode development");
    expect(webPackage.scripts["preview:sit"]).toBe("vite preview --host 0.0.0.0 --mode sit");
    expect(webPackage.scripts["preview:production"]).toBe("vite preview --host 0.0.0.0 --mode production");
    expect(workspacePackage.scripts["web:dev"]).toBe("pnpm --filter web dev");
    expect(workspacePackage.scripts["web:dev:sit"]).toBe("pnpm --filter web dev:sit");
    expect(workspacePackage.scripts["web:build:development"]).toBe("pnpm --filter web build:development");
    expect(workspacePackage.scripts["web:build:sit"]).toBe("pnpm --filter web build:sit");
    expect(workspacePackage.scripts["web:build:production"]).toBe("pnpm --filter web build:production");
    expect(workspacePackage.scripts["web:preview:development"]).toBe("pnpm --filter web preview:development");
    expect(workspacePackage.scripts["web:preview:sit"]).toBe("pnpm --filter web preview:sit");
    expect(workspacePackage.scripts["web:preview:production"]).toBe("pnpm --filter web preview:production");
  });

  it("keeps the root makefile aligned with the web mode-specific entrypoints", () => {
    // 根 Makefile 是仓库级日常入口，不能继续只停留在旧的单一 `build-web` 包装层。
    // 这里直接守护 root orchestration 与 frontend workspace 脚本同频，避免 mode 设计只更新一半。
    const makefileSource = readWorkspaceFile("../Makefile");

    expect(makefileSource).toContain("dev-web-sit");
    expect(makefileSource).toContain("build-web-development");
    expect(makefileSource).toContain("build-web-sit");
    expect(makefileSource).toContain("build-web-production");
    expect(makefileSource).toContain("$(PNPM) web:dev:sit");
    expect(makefileSource).toContain("$(PNPM) web:build:development");
    expect(makefileSource).toContain("$(PNPM) web:build:sit");
    expect(makefileSource).toContain("$(PNPM) web:build:production");
  });

  it("proxies the Teams Bot webhook path through the same local dev tunnel", async () => {
    // 中文注释：Teams Bot 的 Azure messaging endpoint 在本地联调时会复用 3000
    // dev tunnel；`/teams/bot/messages` 必须先被 Vite 转发到 FastAPI，否则
    // Bot Framework 只会收到前端 HTML，用户在 Teams Chat 中看不到任何回复。
    const config = await resolveDevelopmentViteConfig();
    const proxy = config.server?.proxy;

    expect(proxy).toBeDefined();
    expect(proxy).toHaveProperty("/teams/bot");
    expect(proxy?.["/teams/bot"]).toMatchObject({
      changeOrigin: true,
      target: "http://127.0.0.1:8000",
    });
  });

  it("returns Teams-compatible frame ancestor headers for the local tab host", async () => {
    // 中文注释：Teams Personal Tab 在本地联调时实际跑在 3000 dev server 后面，
    // 如果这里不显式返回允许 Teams 宿主嵌入的 `frame-ancestors`，Teams 客户端会在
    // iframe 启动阶段直接失败，页面还没走到我们自己的 SSO/bootstrap 分支就白屏。
    const config = await resolveDevelopmentViteConfig();
    const headers = config.server?.headers;
    const contentSecurityPolicy = headers?.["Content-Security-Policy"];

    expect(contentSecurityPolicy).toContain("frame-ancestors");
    expect(contentSecurityPolicy).toContain("https://teams.microsoft.com");
    expect(contentSecurityPolicy).toContain("https://*.teams.microsoft.com");
    expect(contentSecurityPolicy).toContain("https://*.cloud.microsoft");
  });
});
