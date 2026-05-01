"use client";

import {
  createContext,
  useContext,
  useEffect,
  type Dispatch,
  type ReactNode,
  type SetStateAction,
} from "react";

import type { WorkspaceAssistantArtifactContext } from "@/lib/workspace-assistant-context";

type WorkspaceAssistantArtifactContextController = {
  artifactContext: WorkspaceAssistantArtifactContext | null;
  setArtifactContext: Dispatch<SetStateAction<WorkspaceAssistantArtifactContext | null>>;
};

const WorkspaceAssistantArtifactContextState =
  createContext<WorkspaceAssistantArtifactContextController | null>(null);

export function WorkspaceAssistantArtifactContextProvider({
  children,
  value,
}: {
  children: ReactNode;
  value: WorkspaceAssistantArtifactContextController;
}) {
  return (
    <WorkspaceAssistantArtifactContextState.Provider value={value}>
      {children}
    </WorkspaceAssistantArtifactContextState.Provider>
  );
}

export function useWorkspaceAssistantArtifactContext(
  artifactContext: WorkspaceAssistantArtifactContext | null,
) {
  const controller = useContext(WorkspaceAssistantArtifactContextState);

  useEffect(() => {
    if (controller == null) {
      return;
    }

    // AI 编辑注释：详情页是 workspace shell 的子路由，只有它知道当前对象的真实
    // detail read model；shell 只负责把这份只读上下文转交给右侧助手。清理时按
    // context_id 做保护，避免用户快速切换详情页时旧页面 unmount 把新页面上下文清空。
    controller.setArtifactContext(artifactContext);
    return () => {
      controller.setArtifactContext((currentContext) => {
        if (currentContext?.context_id !== artifactContext?.context_id) {
          return currentContext;
        }

        return null;
      });
    };
  }, [artifactContext, controller]);
}
