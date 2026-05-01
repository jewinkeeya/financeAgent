import { createElement } from "react";

import { Button } from "@keeya/ui";

import type { MainChatTaskActionEntry } from "@/lib/main-chat-run-result";

export type MainChatTaskActionCopy = {
  actionDescriptions: Record<string, string>;
  actionDirectionLabel: string;
  businessResultNotGenerated: string;
  dismissLabel: string;
  fallbackActionDescription: string;
  fallbackReasonDescription: string;
  fallbackSummary: string;
  fieldLabels: {
    actionFailure: string;
    job: string;
    reason: string;
    status: string;
    verification: string;
  };
  markInvalidDescription: string;
  primaryOpenPending: string;
  primaryOpenTask: string;
  reasonDescriptions: Record<string, string>;
  statusDescriptions: Record<string, string>;
  title: string;
};

type MainChatTaskActionCardProps = {
  copy: MainChatTaskActionCopy;
  entry: MainChatTaskActionEntry;
  onDismiss: () => void;
  onOpen: (entry: MainChatTaskActionEntry) => void;
};

export function MainChatTaskActionCard({
  copy,
  entry,
  onDismiss,
  onOpen,
}: MainChatTaskActionCardProps) {
  const actionDescription = resolveActionDescription(copy, entry);
  const statusItems = [
    entry.taskState
      ? { label: copy.fieldLabels.status, value: resolveStatusDescription(copy, entry.taskState) }
      : null,
    entry.verificationStatus
      ? {
          label: copy.fieldLabels.verification,
          value: resolveStatusDescription(copy, entry.verificationStatus),
        }
      : null,
    entry.primaryReasonCode
      ? { label: copy.fieldLabels.reason, value: resolveReasonDescription(copy, entry.primaryReasonCode) }
      : null,
    entry.actionFailureCode
      ? {
          label: copy.fieldLabels.actionFailure,
          value: resolveStatusDescription(copy, entry.actionFailureCode),
        }
      : null,
    entry.jobId ? { label: copy.fieldLabels.job, value: entry.jobId } : null,
  ].filter((item): item is { label: string; value: string } => item !== null);

  return createElement(
    "article",
    {
      "aria-label": copy.title,
      className:
        "keeya-main-chat-task-action-card mt-3 rounded-lg border border-[#d5dfec] bg-[#f7fafc] p-3 text-[#182033] shadow-[0_10px_24px_rgba(39,55,86,0.08)]",
    },
    createElement(
      "div",
      { className: "flex items-start justify-between gap-3" },
      createElement(
        "div",
        { className: "min-w-0" },
        createElement("h3", { className: "text-[13px] font-bold leading-5" }, copy.title),
        createElement(
          "p",
          {
            className:
              "mt-1 break-words text-[12px] font-semibold leading-5 text-[#40516d]",
          },
          entry.sourceSummary || copy.fallbackSummary,
        ),
      ),
      createElement(
        "button",
        {
          "aria-label": copy.dismissLabel,
          className:
            "grid h-7 w-7 shrink-0 place-items-center rounded-md border border-transparent text-[16px] leading-none text-[#6b7a90] hover:border-[#cbd8e6] hover:bg-white",
          onClick: onDismiss,
          type: "button",
        },
        createElement("span", { "aria-hidden": true }, "x"),
      ),
    ),
    entry.businessResultGenerated === false
      ? createElement(
          "p",
          {
            className:
              "mt-2 rounded-md border border-[#f0cfc8] bg-[#fff8f5] px-2.5 py-2 text-[12px] font-semibold leading-5 text-[#7d2c1f]",
          },
          copy.businessResultNotGenerated,
        )
      : null,
    statusItems.length > 0
      ? createElement(
          "dl",
          { className: "mt-3 grid gap-2 text-[12px] sm:grid-cols-2" },
          statusItems.map((item) =>
            createElement(
              "div",
              {
                className: "min-w-0",
                key: `${item.label}:${item.value}`,
              },
              createElement(
                "dt",
                { className: "text-[11px] font-bold uppercase text-[#67758a]" },
                item.label,
              ),
              createElement(
                "dd",
                {
                  className:
                    "mt-0.5 break-words font-semibold text-[#23314a]",
                },
                item.value,
              ),
            ),
          ),
        )
      : null,
    createElement(
      "div",
      {
        className:
          "mt-3 rounded-md border border-[#dfe8f3] bg-white px-2.5 py-2",
      },
      createElement(
        "p",
        { className: "text-[11px] font-bold uppercase text-[#67758a]" },
        copy.actionDirectionLabel,
      ),
      createElement(
        "p",
        { className: "mt-1 text-[12px] font-semibold leading-5 text-[#2a3953]" },
        actionDescription,
      ),
    ),
    createElement(
      "div",
      { className: "mt-3 flex flex-wrap items-center gap-2" },
      createElement(
        Button,
        {
          className: "text-[13px]",
          onClick: () => onOpen(entry),
          size: "sm",
          type: "button",
        },
        createElement(
          "svg",
          {
            "aria-hidden": true,
            className: "h-4 w-4",
            fill: "none",
            stroke: "currentColor",
            strokeLinecap: "round",
            strokeLinejoin: "round",
            strokeWidth: "2",
            viewBox: "0 0 24 24",
          },
          createElement("path", { d: "M7 17 17 7" }),
          createElement("path", { d: "M8 7h9v9" }),
        ),
        createElement(
          "span",
          null,
          entry.primaryKind === "task_detail"
            ? copy.primaryOpenTask
            : copy.primaryOpenPending,
        ),
      ),
    ),
  );
}

function resolveActionDescription(
  copy: MainChatTaskActionCopy,
  entry: MainChatTaskActionEntry,
) {
  // 中文注释：非正式凭证必须展示“无法作为正式凭证使用”的处理方向，
  // 不把它误导成补供应商、日期、金额等正式发票字段。
  if (
    entry.actionDescriptionKey === "mark_invalid" ||
    entry.requiredActionType === "mark_invalid" ||
    entry.primaryReasonCode === "NON_VOUCHER_DOCUMENT"
  ) {
    return copy.markInvalidDescription;
  }

  // 中文注释：action code 只驱动可读说明，不驱动任务执行。
  // 后端未来新增 action 时，Main Chat 保守展示 fallback，避免把未知动作误当成可执行入口。
  if (entry.actionDescriptionKey !== "fallback") {
    const directDescription = copy.actionDescriptions[entry.actionDescriptionKey];
    if (directDescription) {
      return directDescription;
    }
  }

  if (typeof entry.requiredActionType === "string") {
    const requiredActionDescription = copy.actionDescriptions[entry.requiredActionType];
    if (requiredActionDescription) {
      return requiredActionDescription;
    }
  }

  return copy.fallbackActionDescription;
}

function resolveReasonDescription(copy: MainChatTaskActionCopy, value: string) {
  // 中文注释：风险 reason 是给用户判断下一步的展示层文案；
  // 未知 reason 不直出后端 code，避免新后端枚举变成难懂的 UI 文案。
  return (
    copy.reasonDescriptions[value] ??
    copy.reasonDescriptions[value.toLowerCase()] ??
    copy.fallbackReasonDescription
  );
}

function resolveStatusDescription(copy: MainChatTaskActionCopy, value: string) {
  return copy.statusDescriptions[value] ?? copy.statusDescriptions[value.toLowerCase()] ?? humanizeStatus(value);
}

function humanizeStatus(value: string) {
  return value.replaceAll("_", " ");
}
