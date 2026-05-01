import { describe, expect, it } from "vitest";

import { buildUploadTaskStatusView } from "../../src/lib/upload-task-status-view";
import type { UploadTaskFlowState } from "../../src/lib/upload-task-flow";

describe("upload task status view", () => {
  it("exposes accepted job id and task state immediately", () => {
    const view = buildUploadTaskStatusView(
      {
        ...buildBaseState(),
        fileName: "statement.csv",
        jobId: "job_statement_1",
        jobType: "bank_statement_parse",
        phase: "accepted",
        sourceFileId: "file_statement_1",
        status: "accepted",
        taskState: "queued",
        verificationStatus: "pending",
      },
      testTranslator,
    );

    expect(view.title).toBe("Statement parse accepted");
    expect(view.detailRows).toContainEqual(["Job ID", "job_statement_1"]);
    expect(view.detailRows).toContainEqual(["Task state", "queued"]);
    expect(view.detailRows).toContainEqual(["SourceFile ID", "file_statement_1"]);
  });

  it("exposes an explicit long-running task state after the ten second marker", () => {
    const view = buildUploadTaskStatusView(
      {
        ...buildBaseState(),
        isLongRunning: true,
        jobId: "job_statement_1",
        phase: "polling",
        taskState: "running",
        verificationStatus: "pending",
      },
      testTranslator,
    );

    expect(view.longRunningMessage).toBe("Processing is over 10 seconds. Current task state: running.");
  });

  it("exposes upload and task submit failure states", () => {
    const uploadFailure = buildUploadTaskStatusView(
      {
        ...buildBaseState(),
        errorCode: "upload_failed",
        errorDetail: "network unavailable",
        phase: "error",
      },
      testTranslator,
    );
    const taskSubmitFailure = buildUploadTaskStatusView(
      {
        ...buildBaseState(),
        errorCode: "task_submit_failed",
        errorDetail: "422",
        phase: "error",
      },
      testTranslator,
    );

    expect(uploadFailure.errorMessage).toBe("The SourceFile upload failed. Detail: network unavailable");
    expect(taskSubmitFailure.errorMessage).toBe("Creating the parse task failed. Detail: 422");
  });

});

function buildBaseState(): UploadTaskFlowState {
  return {
    errorCode: null,
    errorDetail: null,
    fileName: null,
    isLongRunning: false,
    jobId: null,
    jobType: null,
    message: null,
    phase: "idle",
    requiredActionType: null,
    sourceFileId: null,
    status: null,
    taskState: null,
    updatedAt: null,
    verificationStatus: null,
  };
}

function testTranslator(key: string, values?: Record<string, number | string>) {
  const message = TEST_MESSAGES[key] ?? key;
  if (!values) {
    return message;
  }
  return Object.entries(values).reduce(
    (nextMessage, [name, value]) => nextMessage.replaceAll(`{${name}}`, String(value)),
    message,
  );
}

const TEST_MESSAGES: Record<string, string> = {
  "upload.acceptedTitle": "Statement parse accepted",
  "upload.actionRequiredTitle": "Statement task requires review",
  "upload.backendStatus": "Backend status",
  "upload.errorDetail": "Detail: {detail}",
  "upload.errorTitle": "Statement upload failed",
  "upload.errors.task_submit_failed": "Creating the parse task failed.",
  "upload.errors.upload_failed": "The SourceFile upload failed.",
  "upload.failedTitle": "Statement task stopped",
  "upload.fileName": "File",
  "upload.idleDescription": "No task.",
  "upload.idleTitle": "No active task",
  "upload.jobId": "Job ID",
  "upload.jobType": "Job type",
  "upload.longRunning": "Processing is over 10 seconds. Current task state: {taskState}.",
  "upload.phaseAccepted": "Accepted",
  "upload.phaseError": "Error",
  "upload.phaseIdle": "Idle",
  "upload.phasePolling": "Polling",
  "upload.phaseSubmitting": "Creating task",
  "upload.phaseTerminal": "Finished",
  "upload.phaseUploading": "Uploading",
  "upload.pollingTitle": "Statement task status updating",
  "upload.queueTitle": "Bank statement task",
  "upload.requiredAction": "Required action",
  "upload.sourceFileId": "SourceFile ID",
  "upload.submittingTitle": "Creating bank statement task",
  "upload.succeededTitle": "Statement parse completed",
  "upload.taskState": "Task state",
  "upload.uploadingTitle": "Uploading statement SourceFile",
  "upload.verificationStatus": "Verification",
};
