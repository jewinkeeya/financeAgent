import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { parseMainChatRunResult } from "../../../src/lib/main-chat-run-result";

const projectRoot = fileURLToPath(new URL("../../../", import.meta.url));

function parseDefaultDataFrames(raw: string) {
  return raw
    .split("\n")
    .filter((line) => line.startsWith("data: "))
    .map((line) => JSON.parse(line.slice("data: ".length)) as Record<string, unknown>);
}

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("main chat SSE compatibility", () => {
  const compatibilityScenarios = [
    {
      name: "disconnect",
      errorCode: "copilot_chat_provider_network_error",
      message: "stream disconnected",
    },
    {
      name: "rate-limit",
      errorCode: "copilot_chat_provider_http_429",
      message: "rate limited",
    },
    {
      name: "timeout",
      errorCode: "copilot_chat_provider_timeout",
      message: "provider timed out",
    },
    {
      name: "tool exception",
      errorCode: "tool_execution_exception",
      message: "tool failed",
    },
  ];

  it.each(compatibilityScenarios)(
    "keeps complete data-frame event evidence for $name",
    ({ errorCode, message }) => {
      const raw = [
        ": keep_alive\n",
        'data: {"type":"RUN_STARTED","keeya_sse_event":"run_started"}\n',
        'data: {"type":"TOOL_CALL_START","toolCallId":"tool_1","toolCallName":"generate_report","keeya_sse_event":"tool_call_started"}\n',
        'data: {"type":"TOOL_CALL_RESULT","toolCallId":"tool_1","messageId":"tool_result_1","content":"{\\"status\\":\\"failed\\"}","keeya_sse_event":"tool_call_result"}\n',
        `data: {"type":"RUN_ERROR","message":"${message}","code":"${errorCode}","keeya_sse_event":"error"}\n`,
        `data: {"type":"RUN_FINISHED","keeya_sse_event":"run_result","result":{"reply_kind":"ocr_task","job_type":"invoice_ocr","job_id":"job_sse","status":"failed","provider_error_code":"${errorCode}","preview":{"business_result_generated":false,"task_state":"failed","verification_status":"FAIL","primary_reason_code":"${errorCode}"}}}\n`,
      ].join("\n");

      const events = parseDefaultDataFrames(raw);
      expect(raw).toContain(": keep_alive");
      expect(events.map((event) => event.keeya_sse_event)).toEqual([
        "run_started",
        "tool_call_started",
        "tool_call_result",
        "error",
        "run_result",
      ]);
      expect(events.map((event) => event.type)).toEqual([
        "RUN_STARTED",
        "TOOL_CALL_START",
        "TOOL_CALL_RESULT",
        "RUN_ERROR",
        "RUN_FINISHED",
      ]);

      const parsed = parseMainChatRunResult(events.at(-1)?.result);
      expect(parsed).toMatchObject({
        diagnostics: { providerErrorCode: errorCode },
        jobId: "job_sse",
        taskState: "failed",
        verificationStatus: "FAIL",
      });
    },
  );

  it("keeps CopilotKit-compatible data frames for keepalive, tool, error, and result events", () => {
    const raw = [
      ": keep_alive\n",
      'data: {"type":"RUN_STARTED","keeya_sse_event":"run_started"}\n',
      'data: {"type":"TOOL_CALL_START","toolCallId":"tool_1","toolCallName":"generate_report","keeya_sse_event":"tool_call_started"}\n',
      'data: {"type":"TOOL_CALL_RESULT","toolCallId":"tool_1","messageId":"tool_result_1","content":"{}","keeya_sse_event":"tool_call_result"}\n',
      'data: {"type":"RUN_ERROR","message":"rate limited","code":"copilot_chat_provider_http_429","keeya_sse_event":"error"}\n',
      'data: {"type":"RUN_FINISHED","keeya_sse_event":"run_result","result":{"reply_kind":"ocr_task","job_type":"invoice_ocr","job_id":"job_1","action_state":"expired","status":"action_required","required_action_type":"upload_missing_file","prompt_selection_hash":"sha256:diagnostic-only","provider_error_code":"copilot_chat_provider_http_429","preview":{"business_result_generated":false,"task_state":"requires_user_action","verification_status":"FAIL"}}}\n',
    ].join("\n");

    const events = parseDefaultDataFrames(raw);
    expect(events.map((event) => event.type)).toEqual([
      "RUN_STARTED",
      "TOOL_CALL_START",
      "TOOL_CALL_RESULT",
      "RUN_ERROR",
      "RUN_FINISHED",
    ]);

    const resultEvent = events.at(-1);
    const parsed = parseMainChatRunResult(resultEvent?.result);
    expect(parsed).toMatchObject({
      actionFailureCode: "token_expired",
      actionState: "expired",
      diagnostics: {
        promptSelectionHash: "sha256:diagnostic-only",
        providerErrorCode: "copilot_chat_provider_http_429",
      },
      jobId: "job_1",
    });
  });

  it("does not make frontend business state depend on named-only SSE events or diagnostics", () => {
    const hookSource = readProjectFile("src/components/copilot/use-main-chat-run-result.ts");
    const parserSource = readProjectFile("src/lib/main-chat-run-result.ts");

    expect(hookSource).toContain("onRunFinishedEvent");
    expect(hookSource).toContain("result");
    expect(hookSource).not.toContain("keeya_sse_event");
    expect(parserSource).toContain("diagnostics");
    expect(parserSource).toContain("UI-driving");
    expect(parserSource).not.toContain("event: run_started");
  });

  it("keeps Web, Desktop, and Teams on the shared MainChatRunResult source", () => {
    const mainChatSource = readProjectFile("src/components/copilot/main-chat-copilot.tsx");
    const hookSource = readProjectFile("src/components/copilot/use-main-chat-run-result.ts");
    const teamsDetailSource = readProjectFile("src/app/teams/tasks/[id]/page.tsx");
    const parserSource = readProjectFile("src/lib/main-chat-run-result.ts");

    expect(mainChatSource).toContain("useMainChatRunResult");
    expect(hookSource).toContain('from "@/lib/main-chat-run-result"');
    expect(hookSource).not.toContain("type MainChatRunResult =");
    expect(hookSource).not.toContain("interface MainChatRunResult");
    expect(teamsDetailSource).toContain(
      'import type { MainChatRunResult } from "@/lib/main-chat-run-result"',
    );
    expect(teamsDetailSource).not.toContain("type MainChatRunResult =");
    expect(teamsDetailSource).not.toContain("interface MainChatRunResult");
    expect(parserSource).toContain("export type MainChatRunResult");
  });
});
