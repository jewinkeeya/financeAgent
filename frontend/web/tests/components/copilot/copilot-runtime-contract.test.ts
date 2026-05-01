import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("copilot runtime contract", () => {
  const providerSource = readProjectFile("src/components/copilot/keeya-copilot-provider.tsx");
  const apiClientSource = readProjectFile("src/lib/api-client.ts");
  const gatewaySource = readProjectFile("src/lib/finance-api-gateway.ts");
  const viteConfigSource = readProjectFile("vite.config.ts");

  it("forwards shared auth context headers to CopilotKit runtime requests", () => {
    expect(apiClientSource).toContain("export function readStoredSessionId()");
    expect(apiClientSource).toContain("readStoredLocalePreference");
    expect(apiClientSource).toContain("buildFinanceApiUrl");
    expect(apiClientSource).toContain("resolveFinanceApiBaseUrl");
    expect(apiClientSource).toContain("VITE_KEEYA_API_GATEWAY_PREFIX");
    expect(providerSource).toContain("readStoredSessionId");
    expect(providerSource).toContain("useLocale");
    expect(providerSource).toContain("LOCALE_REQUEST_HEADER_NAME");
    expect(providerSource).toContain("headers={runtimeHeaders}");
    expect(providerSource).toContain("X-Keeya-Session-Id");
    expect(providerSource).toContain("COPILOT_CLIENT_PLATFORM_HEADER");
    expect(providerSource).toContain("detectMainChatClientPlatform");
    expect(providerSource).toContain('"X-Keeya-Request-Source": CHAT_REQUEST_SOURCE');
    expect(providerSource).toContain("X-Keeya-Request-Source");
    expect(providerSource).toContain('"chat"');
  });

  it("builds the CopilotKit runtime path through the shared API url helper", () => {
    // CopilotKit runtime 必须复用同一套 finance-api 网关清单，
    // 不能继续依赖裸 `/copilotkit` 代理特例。
    expect(providerSource).toContain('const DEFAULT_RUNTIME_PATH = "/copilotkit"');
    expect(providerSource).toContain("buildApiUrl(DEFAULT_RUNTIME_PATH)");
  });

  it("routes general backend traffic through the finance-api gateway prefix in Vite dev", () => {
    // 这条 contract 用来防止前端再次把 `/auth`、`/settings`、`/workspace`
    // 等真实后端根路径直接暴露给浏览器。开发代理应该只暴露 `/finance-api` 一个统一入口，
    // 再在转发阶段 rewrite 回 FastAPI 的真实路径。
    expect(gatewaySource).toContain("normalizeFinanceApiGatewayPrefix");
    expect(gatewaySource).toContain("stripFinanceApiGatewayPrefix");
    expect(viteConfigSource).toContain("VITE_KEEYA_API_GATEWAY_PREFIX");
    expect(viteConfigSource).toContain("normalizeFinanceApiGatewayPrefix");
    expect(viteConfigSource).toContain("stripFinanceApiGatewayPrefix");
    expect(viteConfigSource).toContain("[apiGatewayPrefix]");
    expect(viteConfigSource).not.toContain('"/auth": apiProxyTarget');
    expect(viteConfigSource).not.toContain('"/settings": apiProxyTarget');
    expect(viteConfigSource).not.toContain('"/workspace": apiProxyTarget');
    expect(viteConfigSource).not.toContain('"/ocr": apiProxyTarget');
    expect(viteConfigSource).not.toContain('"/health": apiProxyTarget');
    expect(viteConfigSource).not.toContain('"/copilotkit": apiProxyTarget');
  });
});
