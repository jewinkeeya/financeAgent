import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import {
  collectApprovalSubmitEntriesFromAssistantMessages,
  collectReportResultEntriesFromAssistantMessages,
} from "@/components/copilot/main-chat-run-result-entries";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("main chat run result hook contract", () => {
  it("subscribes imperatively so streaming chunks do not force the whole Main Chat tree to rerender", () => {
    const source = readProjectFile("src/components/copilot/use-main-chat-run-result.ts");

    expect(source).toContain("useAgent");
    expect(source).toContain("updates: []");
    expect(source).toContain("agent.subscribe");
    expect(source).toContain("onMessagesChanged");
    expect(source).toContain("onRunFinishedEvent");
    expect(source).toContain("result");
    expect(source).toContain("anchorMessageId");
    expect(source).toContain("keeya_run_result");
    expect(source).toContain("subscription.unsubscribe()");
    expect(source).not.toContain("UseAgentUpdate.OnMessagesChanged");
    expect(source).not.toContain("TEXT_MESSAGE_CONTENT");
  });

  it("keeps task action cards anchored to the assistant message from the result run", () => {
    const source = readProjectFile("src/components/copilot/main-chat-copilot.tsx");

    expect(source).toContain("useMainChatHistoryRestore");
    expect(source).toContain("detectMainChatClientPlatform");
    expect(source).toContain("taskActionEntry?.anchorMessageId");
    expect(source).toContain("MainChatTaskActionCard");
    expect(source).not.toContain("action_token");
  });

  it("keeps approval submit cards attached to every assistant history message", () => {
    const entries = collectApprovalSubmitEntriesFromAssistantMessages([
      {
        id: "assistant-expense-1",
        metadata: {
          keeya_run_result: {
            approval_submit_card: {
              amount_minor: 18640,
              currency: "EUR",
              purpose_description: "客户拜访费报销",
              status: "draft",
              submit_action: {
                enabled: true,
                ticket_id: "approval_draft_expense_1",
                ticket_version: 1,
                type: "approval.submit_draft",
              },
              ticket_id: "approval_draft_expense_1",
              ticket_type: "expense",
            },
            reply_kind: "approval_submit_card",
          },
        },
        role: "assistant",
      },
      {
        id: "assistant-general-followup",
        metadata: {
          keeya_run_result: {
            reply_kind: "general",
          },
        },
        role: "assistant",
      },
      {
        id: "assistant-expense-2",
        metadata: {
          keeya_run_result: {
            approval_submit_card: {
              amount_minor: 66600,
              currency: "EUR",
              purpose_description: "另一张报销",
              status: "draft",
              submit_action: {
                enabled: true,
                ticket_id: "approval_draft_expense_2",
                ticket_version: 1,
                type: "approval.submit_draft",
              },
              ticket_id: "approval_draft_expense_2",
              ticket_type: "expense",
            },
            reply_kind: "approval_submit_card",
          },
        },
        role: "assistant",
      },
    ]);

    expect(entries.map((entry) => entry.anchorMessageId)).toEqual([
      "assistant-expense-1",
      "assistant-expense-2",
    ]);
    expect(entries.map((entry) => entry.ticketId)).toEqual([
      "approval_draft_expense_1",
      "approval_draft_expense_2",
    ]);
  });

  it("restores report card language from the user message that produced the assistant result", () => {
    const entries = collectReportResultEntriesFromAssistantMessages([
      {
        content: "请生成英文版的2026-05月利润表",
        id: "user-report",
        role: "user",
      },
      {
        id: "assistant-report",
        metadata: {
          keeya_run_result: {
            preview: {
              period_from: "2026-05-01",
              period_to: "2026-05-31",
              reports: [
                {
                  artifact_id: "report_pnl_202605_v1",
                  detail_url: "/app/artifacts/reports/report_pnl_202605_v1",
                  net_income_minor: -631935,
                  report_type: "pnl",
                  revenue_minor: 78000,
                  expense_minor: 709935,
                },
              ],
              warnings: [],
            },
            reply_kind: "report_result",
          },
        },
        role: "assistant",
      },
    ]);

    expect(entries).toHaveLength(1);
    expect(entries[0].anchorMessageId).toBe("assistant-report");
    expect(entries[0].displayLanguage).toBe("en");
  });
});
