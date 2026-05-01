import { fileURLToPath } from "node:url";

import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

import {
  normalizeFinanceApiGatewayPrefix,
  stripFinanceApiGatewayPrefix,
} from "./src/lib/finance-api-gateway";

const TEAMS_BOT_WEBHOOK_PROXY_PREFIX = "/teams/bot";
const TEAMS_TAB_FRAME_ANCESTOR_ALLOWLIST = [
  "'self'",
  "https://teams.microsoft.com",
  "https://*.teams.microsoft.com",
  "https://*.cloud.microsoft",
  "https://*.office.com",
  "https://*.microsoft365.com",
  "https://outlook.office.com",
  "https://outlook.office365.com",
].join(" ");
const TEAMS_TAB_CONTENT_SECURITY_POLICY = `frame-ancestors ${TEAMS_TAB_FRAME_ANCESTOR_ALLOWLIST};`;

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const configuredApiBaseUrl = (env.VITE_KEEYA_API_BASE_URL ?? "").trim();
  const configuredApiGatewayPrefix = (env.VITE_KEEYA_API_GATEWAY_PREFIX ?? "").trim();
  const apiProxyTarget = env.VITE_KEEYA_API_PROXY_TARGET || "http://127.0.0.1:8000";
  const apiGatewayPrefix = configuredApiGatewayPrefix
    ? normalizeFinanceApiGatewayPrefix(configuredApiGatewayPrefix)
    : null;

  if (!configuredApiBaseUrl && !apiGatewayPrefix) {
    throw new Error(
      "Missing frontend API routing config. Define VITE_KEEYA_API_BASE_URL or VITE_KEEYA_API_GATEWAY_PREFIX in frontend/web/.env, .env.local, .env.development, .env.sit, or .env.production.",
    );
  }

  return {
    plugins: [react()],
    resolve: {
      alias: {
        "@": fileURLToPath(new URL("./src", import.meta.url)),
      },
    },
    server: {
      port: 3000,
      allowedHosts: [".ngrok-free.dev", ".ngrok.io"],
      headers: {
        // 中文注释：Teams Personal Tab 在本地联调时会把当前 Vite dev server 页面嵌进
        // Teams/Microsoft 365 宿主 iframe。若 dev server 不返回允许这些宿主作为
        // `frame-ancestors` 的 CSP，Teams 会在页面真正加载前直接报宿主级失败，
        // 触发白屏或 `failed reason: Ocdi`，而不是进入我们自己的 React/SDK 逻辑。
        "Content-Security-Policy": TEAMS_TAB_CONTENT_SECURITY_POLICY,
      },
      proxy: {
        ...(apiGatewayPrefix
          ? {
              // 同源 gateway 模式下，浏览器只暴露 env 指定的统一入口；
              // `buildApiUrl()` 会先补这个前缀，Vite 再按同一个 env 值 rewrite 回 FastAPI。
              // 这样 gateway 名字可以随部署环境切换，而不是写死在工程代码里。
              [apiGatewayPrefix]: {
                changeOrigin: true,
                rewrite: (path: string) => stripFinanceApiGatewayPrefix(path, apiGatewayPrefix),
                target: apiProxyTarget,
                // 审批实时事件也走同一个 `/finance-api` 网关；显式打开 ws
                // 代理，避免本地浏览器通过 Vite 访问时升级请求停在前端开发服务器。
                ws: true,
              },
            }
          : {}),
        // 中文注释：本地 Teams sideload 包通常把同一个 3000 dev tunnel 配给
        // Personal Tab 和 Azure Bot messaging endpoint。Bot Framework 会直接请求
        // `/teams/bot/messages`，不能经过浏览器侧 `/finance-api` 适配层；这里保留
        // FastAPI 的真实 webhook 路径，并只在 Vite dev server 边界转发到 API。
        [TEAMS_BOT_WEBHOOK_PROXY_PREFIX]: {
          changeOrigin: true,
          target: apiProxyTarget,
        },
      },
    },
  };
});
