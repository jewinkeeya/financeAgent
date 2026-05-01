import { describe, expect, it } from "vitest";

import {
  countOpenPendingInboxItems,
  countPendingInboxDisplayItems,
  filterPendingInboxDisplayItems,
} from "../../src/lib/task-inbox-summary";
import type { TaskInboxItem } from "../../src/lib/task-inbox-types";

function buildTaskInboxItem(overrides: Partial<TaskInboxItem> = {}): TaskInboxItem {
  return {
    action_expires_at: null,
    action_round: null,
    action_state: "readonly",
    action_token: null,
    business_context: null,
    business_ref_id: "source-file-1",
    business_ref_type: "source_file",
    business_title: null,
    blocker_surface: null,
    deadline_at: null,
    deeplink_url: null,
    display_summary: "invoice OCR task accepted",
    is_latest_message: true,
    item_id: "item-1",
    item_ref_type: "job",
    job_id: "job-1",
    job_state: "queued",
    job_type: "invoice_ocr",
    job_version: 1,
    latest_deeplink_url: null,
    latest_job_id: null,
    latest_message: "invoice OCR task accepted",
    latest_notification_id: null,
    message_status: "sent",
    message_version: 1,
    next_action: null,
    ocr_candidate: null,
    reason_code: null,
    reason_message: null,
    recommended_action: null,
    requested_message_version: null,
    required_actor_ref: null,
    required_actor_role: "finance",
    source_file_id: "source-file-1",
    stale_reason: null,
    submitted_at: null,
    submitter_label: null,
    verification_status: "pending",
    work_item_id: null,
    work_item_state: null,
    ...overrides,
  };
}

describe("task inbox summary", () => {
  it("counts only actionable items as Pending work", () => {
    const readonlyItem = buildTaskInboxItem({ item_id: "readonly-hidden" });
    const expiredItem = buildTaskInboxItem({
      action_state: "expired",
      item_id: "expired-hidden",
    });
    const staleItem = buildTaskInboxItem({
      action_state: "open_latest",
      item_id: "stale-hidden",
    });
    const actionableItem = buildTaskInboxItem({
      action_state: "actionable",
      item_id: "actionable-visible",
    });
    const actionableApprovalItem = buildTaskInboxItem({
      action_state: "actionable",
      business_ref_id: "approval-1",
      business_ref_type: "approval_ticket",
      item_id: "approval-hidden",
      job_type: "approval",
    });

    // AI 编辑注释：Pending 的产品口径已经收敛成“当前用户可推进的有效待办”。
    // readonly / expired / open_latest 仍可从任务详情或异常入口回看，但不能污染侧栏徽标和列表计数。
    // approval_ticket 即使仍被旧后端投影为 actionable，也属于 Approvals 分支，
    // 不能继续进入 Pending 列表或 Pending 计数，避免同一审批单被两个分支重复承接。
    const items = [readonlyItem, expiredItem, staleItem, actionableItem, actionableApprovalItem];
    expect(filterPendingInboxDisplayItems(items).map((item) => item.item_id)).toEqual([
      "actionable-visible",
    ]);
    expect(countOpenPendingInboxItems(items)).toBe(1);
    expect(countPendingInboxDisplayItems(items)).toBe(1);
  });

  it("keeps completed confirmed OCR items out of Pending display counts", () => {
    const completedConfirmedOcrItem = buildTaskInboxItem({
      item_id: "completed-confirmed-ocr",
      job_state: "succeeded",
      ocr_candidate: {
        confirmation_status: "confirmed",
        confirmed_fields_present: true,
        fields: [],
        reason_codes: [],
        source: "normalized_value",
      },
    });

    // AI 编辑注释：已完成且确认过的 OCR 任务只保留详情回看价值，
    // 不应该重新出现在 Pending 列表或侧栏计数里，避免终态记录持续制造待办噪音。
    expect(filterPendingInboxDisplayItems([completedConfirmedOcrItem])).toEqual([]);
    expect(countPendingInboxDisplayItems([completedConfirmedOcrItem])).toBe(0);
  });
});
