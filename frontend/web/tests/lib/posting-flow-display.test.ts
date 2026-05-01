import { describe, expect, it } from "vitest";

import {
  buildPostingFlowChartSegments,
  formatPostingFlowAmount,
  formatPostingFlowApprovalStatus,
  formatPostingFlowDate,
  formatPostingFlowStageSummary,
  formatPostingFlowTicketType,
  formatPostingFlowTimelineEventDescription,
  formatPostingFlowTimelineEventLabel,
  normalizePostingFlowStatus,
  toPostingFlowSummaryMetrics,
} from "../../src/lib/posting-flow-display";

const t = (key: string) => `t:${key}`;

describe("posting flow display helpers", () => {
  it("uses backend summary counts for metrics and chart segments", () => {
    const summary = {
      draft: 0,
      not_started: 1,
      partially_posted: 2,
      pending_posting: 3,
      posted: 4,
      reversed: 0,
      total: 10,
    };

    // AI 编辑注释：Posting Flow 顶部统计和饼图必须消费后端 summary。
    // 前端不能从当前页 rows reduce 出全局状态，否则分页或筛选会改变财务状态口径。
    expect(toPostingFlowSummaryMetrics(summary)).toEqual({
      draft: 0,
      notStarted: 1,
      partiallyPosted: 2,
      pendingPosting: 3,
      posted: 4,
      reversed: 0,
      total: 10,
    });
    expect(buildPostingFlowChartSegments(summary).map((segment) => segment.status)).toEqual([
      "not_started",
      "pending_posting",
      "partially_posted",
      "posted",
    ]);
  });

  it("formats payload facts without deriving settlement or report readiness in the browser", () => {
    expect(formatPostingFlowAmount(12050, "EUR", "en-US")).toBe("€120.50");
    expect(formatPostingFlowDate("2026-04-21T00:00:00Z", "en-US")).toBe("Apr 21, 2026");
    expect(normalizePostingFlowStatus("Partially Posted")).toBe("partially_posted");
    expect(normalizePostingFlowStatus(null)).toBe("not_started");
  });

  it("maps backend enums through i18n keys instead of exposing raw codes", () => {
    // AI 编辑注释：后端 payload 保留 canonical enum code；用户可见页面必须在
    // display helper 中统一映射，避免 `vendor_payment` / `review_required`
    // 这类内部状态码出现在 UI 文案里。
    expect(formatPostingFlowTicketType("vendor_payment", "fallback", t)).toBe("t:ticketType.vendor_payment");
    expect(formatPostingFlowApprovalStatus("pending_finance", "fallback", t)).toBe(
      "t:approvalStatus.pending_finance",
    );
    expect(formatPostingFlowStageSummary({ status: "partially_settled" }, "fallback", t)).toBe(
      "t:stageStatus.partially_settled",
    );
    expect(
      formatPostingFlowTimelineEventLabel(
        {
          happened_at: "2026-04-21T00:00:00Z",
          label: "expense_recognition",
          status: "posted",
        },
        "fallback",
        t,
      ),
    ).toBe("t:eventType.expense_recognition");
    expect(formatPostingFlowTimelineEventDescription("31_60", "fallback", t)).toBe(
      "t:agingBucket.31_60",
    );
    expect(formatPostingFlowTimelineEventDescription("JE-001", "fallback", t)).toBe("JE-001");
  });

  it("keeps timeline descriptions renderable when backend identifiers are numeric", () => {
    // AI 编辑注释：PostgreSQL 运行库里 accounting event / journal entry id 可能是 BIGINT。
    // 详情页只需要把这些 id 当作可展示的 trace reference，不能因为类型不是 string
    // 就在 `.trim()` 处抛错并导致 Open detail 整页空白。
    const numericTraceId = 1445247033958150;
    expect(formatPostingFlowTimelineEventDescription(numericTraceId, "fallback", t)).toBe(
      String(numericTraceId),
    );
  });
});
