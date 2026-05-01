"use client";

import { CopilotKitProvider } from "@copilotkit/react-core/v2";
import { type ReactNode } from "react";

import { buildApiUrl, readStoredSessionId } from "@/lib/api-client";
import {
  COPILOT_CLIENT_PLATFORM_HEADER,
  detectMainChatClientPlatform,
} from "@/lib/copilot-client-platform";
import { buildCopilotChatAttachmentProperties } from "@/lib/copilot-chat-attachments";
import { useLocale } from "@/i18n/i18n-provider";
import { LOCALE_REQUEST_HEADER_NAME } from "@/i18n/locales";

const DEFAULT_RUNTIME_PATH = "/copilotkit";
const CHAT_REQUEST_SOURCE = "chat";

type KeeyaCopilotProviderProps = {
  children: ReactNode;
};

export function KeeyaCopilotProvider({ children }: KeeyaCopilotProviderProps) {
  const locale = useLocale();
  const sessionId = readStoredSessionId();
  const clientPlatform = detectMainChatClientPlatform();

  // CopilotKit 的网络请求不会自动复用项目里的 `requestJson` 包装层，
  // 所以 provider 必须显式补齐 session/request-source/locale 三类头。
  // 这里直接读取当前 render 的 locale，可以保证用户切换语言后，新建聊天请求立刻带上最新标记。
  // 同时补齐 `client_platform`，让后端能把 web/desktop Main Chat 历史物理隔离保存。
  const runtimeHeaders = {
    ...(sessionId ? { "X-Keeya-Session-Id": sessionId } : {}),
    [LOCALE_REQUEST_HEADER_NAME]: locale,
    [COPILOT_CLIENT_PLATFORM_HEADER]: clientPlatform,
    "X-Keeya-Request-Source": CHAT_REQUEST_SOURCE,
  };

  return (
    <CopilotKitProvider
      headers={runtimeHeaders}
      runtimeUrl={import.meta.env.VITE_COPILOTKIT_RUNTIME_URL ?? buildApiUrl(DEFAULT_RUNTIME_PATH)}
      properties={buildCopilotChatAttachmentProperties({
        app: "keeya-finance-web",
        channel: "desktop",
        client_platform: clientPlatform,
      })}
      showDevConsole={false}
    >
      {children}
    </CopilotKitProvider>
  );
}
