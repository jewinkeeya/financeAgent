export const COPILOT_CLIENT_PLATFORM_HEADER = "X-Keeya-Client-Platform";

export type CopilotClientPlatform = "web" | "desktop" | "team_bot";
export type MainChatClientPlatform = Exclude<CopilotClientPlatform, "team_bot">;

declare global {
  interface Window {
    __TAURI__?: unknown;
    __TAURI_INTERNALS__?: unknown;
  }
}

export function detectBrowserClientPlatform(): MainChatClientPlatform {
  if (typeof window === "undefined") {
    return "web";
  }

  // 中文注释：当前桌面端由 Tauri 包壳，同一套 `frontend/web` 代码会运行在浏览器
  // 和 Tauri WebView 中。这里不引入额外运行时依赖，只通过 Tauri 注入的全局对象
  // 识别“desktop”入口，剩余场景统一按普通浏览器 `web` 处理。
  if (window.__TAURI__ !== undefined || window.__TAURI_INTERNALS__ !== undefined) {
    return "desktop";
  }

  return "web";
}

export function detectMainChatClientPlatform(): MainChatClientPlatform {
  // 中文注释：Main Chat、路由守卫和后续 Web/Desktop 共用逻辑都依赖同一套宿主识别。
  // 保留这个历史命名的导出，避免 Copilot 相关调用方迁移时出现第二套平台判断。
  return detectBrowserClientPlatform();
}
