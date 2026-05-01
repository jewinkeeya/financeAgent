"use client";

import { type CopilotChatInputProps } from "@copilotkit/react-core/v2";
import { useRef, type ComponentType } from "react";

import type { QueuedChatSubmission } from "@/components/copilot/chat-submission-queue";
import {
  KeeyaComposerInput,
  type CopilotUiCopy,
} from "@/components/copilot/keeya-copilot-composer";

type StableComposerInputSlotState = {
  copy: CopilotUiCopy;
  hasAttachments: boolean;
  hasUploadingAttachment: boolean;
  hidePlaceholder?: boolean;
  layout?: "default" | "sidebar";
  onQueueMessage?: (submitText: string, displayText?: string) => boolean | void;
  onRemoveQueuedSubmission?: (submissionId: string) => void;
  queuedSubmissions?: QueuedChatSubmission[];
};

/**
 * 让 CopilotKit 的输入插槽在整个聊天会话生命周期内保持同一个组件实例。
 * 这样发送消息导致的运行态、队列态变化只会更新插槽读取到的最新数据，
 * 不会把 textarea 整棵子树卸载重建，从而避免输入焦点在发送后丢失。
 */
export function useStableComposerInputSlot(
  state: StableComposerInputSlotState,
  displayName: string,
): ComponentType<CopilotChatInputProps> {
  const stateRef = useRef(state);
  /**
   * 中文注释：插槽组件实例固定后，渲染期只能通过 ref 读取最新状态。
   * 这里每次 render 都同步覆盖 ref，确保附件、排队消息和运行态对 UI 仍然实时可见。
   */
  stateRef.current = state;
  const slotRef = useRef<ComponentType<CopilotChatInputProps> | null>(null);

  if (slotRef.current === null) {
    /**
     * 中文注释：只在首次渲染时创建一次输入插槽，后续复用同一个函数引用。
     * CopilotChatView 收到稳定的 input 组件后，就不会因为父组件状态变化而重新挂载输入框。
     */
    const InputSlot = function StableComposerInputSlot(
      inputProps: CopilotChatInputProps,
    ) {
      const latestState = stateRef.current;

      return (
        <KeeyaComposerInput
          copy={latestState.copy}
          {...inputProps}
          hasAttachments={latestState.hasAttachments}
          hasUploadingAttachment={latestState.hasUploadingAttachment}
          hidePlaceholder={latestState.hidePlaceholder}
          layout={latestState.layout}
          onQueueMessage={latestState.onQueueMessage}
          onRemoveQueuedSubmission={latestState.onRemoveQueuedSubmission}
          queuedSubmissions={latestState.queuedSubmissions}
        />
      );
    };

    InputSlot.displayName = displayName;
    slotRef.current = InputSlot;
  }

  return slotRef.current;
}
