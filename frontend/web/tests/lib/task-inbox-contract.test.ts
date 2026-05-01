import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("task inbox frontend contract", () => {
  it("tracks the backend response fields required by the Inbox API", () => {
    const source = readProjectFile("src/lib/tasks-api.ts");

    for (const field of [
      "action_state",
      "action_token",
      "blocker_surface",
      "business_context",
      "business_ref_id",
      "business_ref_type",
      "business_title",
      "display_summary",
      "is_latest_message",
      "item_id",
      "item_ref_type",
      "job_id",
      "job_state",
      "latest_deeplink_url",
      "latest_notification_id",
      "message_version",
      "reason_code",
      "reason_message",
      "recommended_action",
      "requested_message_version",
      "source_file_id",
      "stale_reason",
      "submitted_at",
      "submitter_label",
      "verification_status",
    ]) {
      expect(source).toContain(field);
    }
  });

  it("keeps Pending and Teams pages off the static workspace demo data source", () => {
    expect(readProjectFile("src/app/app/pending/page.tsx")).not.toContain("workspace-demo-data");
    expect(readProjectFile("src/app/app/tasks/[id]/page.tsx")).not.toContain("workspace-demo-data");
    expect(readProjectFile("src/app/teams/tasks/page.tsx")).not.toContain("workspace-demo-data");
    expect(readProjectFile("src/app/teams/tasks/[id]/page.tsx")).not.toContain("workspace-demo-data");
  });
});
