import { useAgent } from "@copilotkit/react-core/v2";
import { useEffect, useState, useCallback } from "react";

import {
  buildMainChatTaskActionEntry,
  type MainChatTaskActionEntry,
} from "@/lib/main-chat-run-result";
import {
  buildMainChatApprovalSubmitEntry,
  type MainChatApprovalSubmitEntry,
  withMainChatApprovalOriginalCardAnchors,
} from "@/lib/main-chat-approval-submit-card";
import {
  buildTaskActionEntryFromLatestAssistantMessage,
  collectApprovalSubmitEntriesFromAssistantMessages,
  collectReportResultEntriesFromAssistantMessages,
  findLatestAssistantMessageId,
  findLatestUserMessageTextBeforeLatestAssistantMessage,
  type MainChatRunResultMessageLike,
} from "@/components/copilot/main-chat-run-result-entries";
import {
  buildMainChatReportResultEntry,
  type MainChatReportResultEntry,
} from "@/lib/main-chat-report-result-card";

type UseMainChatRunResultInput = {
  agentId: string;
  threadId: string;
};

export function useMainChatRunResult({
  agentId,
  threadId,
}: UseMainChatRunResultInput) {
  const { agent } = useAgent({
    agentId,
    threadId,
    updates: [],
  });
  const [taskActionEntry, setTaskActionEntry] =
    useState<MainChatTaskActionEntry | null>(null);
  const [approvalSubmitEntries, setApprovalSubmitEntries] = useState<
    MainChatApprovalSubmitEntry[]
  >([]);
  const [reportResultEntries, setReportResultEntries] = useState<
    MainChatReportResultEntry[]
  >([]);

  useEffect(() => {
    const updateTaskActionEntry = (nextEntry: MainChatTaskActionEntry | null) => {
      if (!nextEntry) {
        return;
      }

      setTaskActionEntry((currentEntry) => {
        if (isSameTaskActionEntry(currentEntry, nextEntry)) {
          return currentEntry;
        }
        return nextEntry;
      });
    };
    const updateApprovalSubmitEntries = (nextEntries: MainChatApprovalSubmitEntry[]) => {
      if (nextEntries.length === 0) {
        return;
      }

      setApprovalSubmitEntries((currentEntries) =>
        mergeApprovalSubmitEntries(currentEntries, nextEntries),
      );
    };
    const updateApprovalSubmitEntry = (nextEntry: MainChatApprovalSubmitEntry | null) => {
      if (!nextEntry) {
        return;
      }

      updateApprovalSubmitEntries([nextEntry]);
    };
    const updateReportResultEntries = (nextEntries: MainChatReportResultEntry[]) => {
      if (nextEntries.length === 0) {
        return;
      }

      setReportResultEntries((currentEntries) =>
        mergeReportResultEntries(currentEntries, nextEntries),
      );
    };
    const updateReportResultEntry = (nextEntry: MainChatReportResultEntry | null) => {
      if (!nextEntry) {
        return;
      }

      updateReportResultEntries([nextEntry]);
    };

    const syncTaskActionEntryFromMessages = (
      messages: ReadonlyArray<MainChatRunResultMessageLike>,
    ) => {
      const restoredEntry = buildTaskActionEntryFromLatestAssistantMessage(messages);
      const restoredApprovalSubmitEntries =
        collectApprovalSubmitEntriesFromAssistantMessages(messages);
      const restoredReportResultEntries =
        collectReportResultEntriesFromAssistantMessages(messages);

      if (restoredEntry) {
        // 中文注释：页面重新进入 Main Chat 时不会再收到当时的 RUN_FINISHED 事件，
        // 因此这里要从已恢复的 assistant message.metadata.keeya_run_result 里
        // 重新构建任务卡，保证 OCR/流水这类待处理入口不会因为路由切换而消失。
        // 同时这里通过“相同 entry 不重复 setState”的守门，避免 streaming 期间
        // 每个消息变更都把整个 Main Chat 顶层组件再渲染一遍，造成窗口抖动。
        updateTaskActionEntry(restoredEntry);
      }
      // 中文注释：P05-A 审批提交卡是对话历史中每条 assistant 回复的反馈结果。
      // 因此恢复时必须扫描当前消息列表中的所有 assistant metadata，而不是只取最新一条；
      // 否则用户继续追问时，旧审批卡会被新的 run result 移走或覆盖。
      updateApprovalSubmitEntries(restoredApprovalSubmitEntries);
      updateReportResultEntries(restoredReportResultEntries);
    };

    syncTaskActionEntryFromMessages(agent.messages);

    // 中文注释：CopilotKit 的消息列表不会包含 RUN_FINISHED.result；
    // Main Chat 需要订阅同一 thread agent 的结束事件，才能拿到后端返回的
    // 任务状态、失败主因和 required action，并且继续让正文消息由原组件渲染。
    const subscription = agent.subscribe({
      onMessagesChanged: ({ messages }) => {
        syncTaskActionEntryFromMessages(messages);
      },
      onRunFinishedEvent: ({ result, messages }) => {
        const anchorMessageId = findLatestAssistantMessageId(messages);
        const userMessageText = findLatestUserMessageTextBeforeLatestAssistantMessage(messages);
        const nextEntry = buildMainChatTaskActionEntry(result, { anchorMessageId });
        const nextApprovalSubmitEntry = buildMainChatApprovalSubmitEntry(result, { anchorMessageId });
        const nextReportResultEntry = buildMainChatReportResultEntry(result, {
          anchorMessageId,
          userMessageText,
        });

        updateTaskActionEntry(nextEntry);
        updateApprovalSubmitEntry(nextApprovalSubmitEntry);
        updateReportResultEntry(nextReportResultEntry);
      },
    });

    return () => {
      subscription.unsubscribe();
    };
  }, [agent]);

  const dismissTaskActionEntry = useCallback(() => {
    setTaskActionEntry(null);
  }, []);

  return {
    approvalSubmitEntries,
    dismissTaskActionEntry,
    reportResultEntries,
    taskActionEntry,
  };
}

function isSameTaskActionEntry(
  currentEntry: MainChatTaskActionEntry | null,
  nextEntry: MainChatTaskActionEntry | null,
) {
  // 中文注释：这里显式按 UI 关心的字段做稳定比较。
  // Main Chat 在 streaming 期间会收到大量 `onMessagesChanged` 事件，如果每次都把等价的任务卡
  // 当作“新对象”写回 state，就会把父层聊天视图反复重渲染，表现为窗口抖动或滚动条跳动。
  if (!currentEntry || !nextEntry) {
    return currentEntry === nextEntry;
  }

  return (
    currentEntry.anchorMessageId === nextEntry.anchorMessageId &&
    currentEntry.actionDescriptionKey === nextEntry.actionDescriptionKey &&
    currentEntry.actionFailureCode === nextEntry.actionFailureCode &&
    currentEntry.businessResultGenerated === nextEntry.businessResultGenerated &&
    currentEntry.jobId === nextEntry.jobId &&
    currentEntry.jobType === nextEntry.jobType &&
    currentEntry.primaryHref === nextEntry.primaryHref &&
    currentEntry.primaryKind === nextEntry.primaryKind &&
    currentEntry.primaryReasonCode === nextEntry.primaryReasonCode &&
    currentEntry.requiredActionType === nextEntry.requiredActionType &&
    currentEntry.sourceSummary === nextEntry.sourceSummary &&
    currentEntry.taskState === nextEntry.taskState &&
    currentEntry.verificationStatus === nextEntry.verificationStatus
  );
}

function isSameApprovalSubmitEntry(
  currentEntry: MainChatApprovalSubmitEntry | null,
  nextEntry: MainChatApprovalSubmitEntry | null,
) {
  // 中文注释：审批提交卡同样挂在 streaming 消息流上，比较字段必须只覆盖
  // UI 展示和 submit adapter 所需的白名单模型，不能把原始 run result 放进 state。
  if (!currentEntry || !nextEntry) {
    return currentEntry === nextEntry;
  }

  return JSON.stringify(currentEntry) === JSON.stringify(nextEntry);
}

function mergeApprovalSubmitEntries(
  currentEntries: MainChatApprovalSubmitEntry[],
  nextEntries: MainChatApprovalSubmitEntry[],
) {
  const mergedByAnchor = new Map(
    currentEntries.map((entry) => [entry.anchorMessageId, entry] as const),
  );
  let changed = false;

  for (const nextEntry of nextEntries) {
    const currentEntry = mergedByAnchor.get(nextEntry.anchorMessageId) ?? null;
    if (isSameApprovalSubmitEntry(currentEntry, nextEntry)) {
      continue;
    }

    // AI 编辑注释：同一个 assistant message 的审批卡可以被 RUN_FINISHED 或历史恢复重复发现。
    // 这里按 anchorMessageId 覆盖同位卡片，同时保留其他历史消息的卡片，避免全局单例导致旧卡消失。
    mergedByAnchor.set(nextEntry.anchorMessageId, nextEntry);
    changed = true;
  }

  if (!changed && currentEntries.length === mergedByAnchor.size) {
    return currentEntries;
  }

  const orderedEntries: MainChatApprovalSubmitEntry[] = [];
  const appendedAnchorIds = new Set<string>();
  for (const currentEntry of currentEntries) {
    const mergedEntry = mergedByAnchor.get(currentEntry.anchorMessageId);
    if (mergedEntry) {
      orderedEntries.push(mergedEntry);
      appendedAnchorIds.add(currentEntry.anchorMessageId);
    }
  }
  for (const nextEntry of nextEntries) {
    if (appendedAnchorIds.has(nextEntry.anchorMessageId)) {
      continue;
    }
    orderedEntries.push(nextEntry);
    appendedAnchorIds.add(nextEntry.anchorMessageId);
  }

  return withMainChatApprovalOriginalCardAnchors(orderedEntries);
}

function mergeReportResultEntries(
  currentEntries: MainChatReportResultEntry[],
  nextEntries: MainChatReportResultEntry[],
) {
  const mergedByAnchor = new Map(
    currentEntries.map((entry) => [entry.anchorMessageId, entry] as const),
  );
  let changed = false;

  for (const nextEntry of nextEntries) {
    const currentEntry = mergedByAnchor.get(nextEntry.anchorMessageId) ?? null;
    if (currentEntry && JSON.stringify(currentEntry) === JSON.stringify(nextEntry)) {
      continue;
    }

    // AI 编辑注释：同一条 assistant 回复只保留一张报表结果卡片；
    // 新 run 或历史恢复重复发现同一锚点时覆盖同位卡，不影响其它历史报表卡。
    mergedByAnchor.set(nextEntry.anchorMessageId, nextEntry);
    changed = true;
  }

  if (!changed && currentEntries.length === mergedByAnchor.size) {
    return currentEntries;
  }

  const orderedEntries: MainChatReportResultEntry[] = [];
  const appendedAnchorIds = new Set<string>();
  for (const currentEntry of currentEntries) {
    const mergedEntry = mergedByAnchor.get(currentEntry.anchorMessageId);
    if (mergedEntry) {
      orderedEntries.push(mergedEntry);
      appendedAnchorIds.add(currentEntry.anchorMessageId);
    }
  }
  for (const nextEntry of nextEntries) {
    if (appendedAnchorIds.has(nextEntry.anchorMessageId)) {
      continue;
    }
    orderedEntries.push(nextEntry);
    appendedAnchorIds.add(nextEntry.anchorMessageId);
  }

  return orderedEntries;
}
