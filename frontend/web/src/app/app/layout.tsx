import type { ReactNode } from "react";

import { KeeyaCopilotProvider } from "@/components/copilot/keeya-copilot-provider";
import { WorkspaceShell } from "@/components/workspace/workspace-shell";

export default function AppWorkspaceLayout({ children }: { children: ReactNode }) {
  /**
   *    * 工作区壳层不再额外挂一层“先拉 workspace context 再分发”的包装。
   * 当前聊天与设置页都可以直接依赖各自已有的数据来源，避免为了聊天背景重复维护一条额外接口。
   */
  return (
    <KeeyaCopilotProvider>
      <WorkspaceShell>{children}</WorkspaceShell>
    </KeeyaCopilotProvider>
  );
}
