import { describe, expect, it } from "vitest";

import {
  buildFailedChatAttachment,
  buildFailedChatAttachmentId,
  clearFailedChatAttachmentForFile,
  upsertFailedChatAttachment,
} from "@/components/copilot/chat-attachment-failure-state";

describe("chat attachment failure state", () => {
  it("builds a stable failure id from file name, size, and mime type", () => {
    expect(
      buildFailedChatAttachmentId({
        name: "receipt.pdf",
        size: 128,
        type: "application/pdf",
      }),
    ).toBe("receipt.pdf::128::application/pdf");
  });

  it("upserts the latest failure message for the same file instead of duplicating rows", () => {
    const firstFailure = {
      file: new File(["a"], "receipt.pdf", { type: "application/pdf" }),
      message: "first upload failed",
      reason: "upload-failed" as const,
    };
    const secondFailure = {
      file: new File(["a"], "receipt.pdf", { type: "application/pdf" }),
      message: "session expired",
      reason: "upload-failed" as const,
    };

    const afterFirst = upsertFailedChatAttachment([], firstFailure);
    const afterSecond = upsertFailedChatAttachment(afterFirst, secondFailure);

    expect(afterSecond).toHaveLength(1);
    expect(afterSecond[0]).toMatchObject({
      errorMessage: "session expired",
      fileName: "receipt.pdf",
    });
  });

  it("clears the failure row when the same file later uploads successfully", () => {
    const failedAttachment = buildFailedChatAttachment({
      file: new File(["a"], "statement.csv", { type: "text/csv" }),
      message: "upload failed",
      reason: "upload-failed",
    });

    const remaining = clearFailedChatAttachmentForFile(
      [failedAttachment],
      {
        name: "statement.csv",
        size: 1,
        type: "text/csv",
      },
    );

    expect(remaining).toEqual([]);
  });
});
