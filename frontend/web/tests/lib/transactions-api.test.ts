import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { beforeEach, describe, expect, it, vi } from "vitest";

import { requestJson } from "@/lib/api-client";
import {
  buildTransactionAllocationDraftPath,
  buildTransactionAllocationsPath,
  buildPcgCategoriesPath,
  buildRunClassificationPath,
  buildTransactionDetailPath,
  buildTransactionsListPath,
  fetchTransactionAllocationDraft,
  saveTransactionClassification,
  submitTransactionAllocations,
} from "../../src/lib/transactions-api";

vi.mock("@/lib/api-client", () => ({
  requestJson: vi.fn(),
}));

const projectRoot = fileURLToPath(new URL("../../", import.meta.url));
const requestJsonMock = vi.mocked(requestJson);

function readProjectFile(path: string) {
  return readFileSync(`${projectRoot}${path}`, "utf8");
}

describe("transactions api adapter", () => {
  beforeEach(() => {
    requestJsonMock.mockReset();
  });

  it("builds api-prefixed list, detail, and run-classification paths with explicit query parameters", () => {
    // 分类工作台实际命中的是 FastAPI classification router，
    // 该 router 统一挂在 `/api` 前缀下。这里显式守护列表、详情和批量分类三个
    // 入口，避免前端退回到根路径请求后再触发 404。
    expect(
      buildTransactionsListPath({
        classification_status: "user_corrected",
        page: 2,
        page_size: 25,
        period_from: "2026-04-01",
        period_to: "2026-04-30",
        reconciliation_status: "matched",
      }),
    ).toBe(
      "/api/transactions?period_from=2026-04-01&period_to=2026-04-30&classification_status=user_corrected&reconciliation_status=matched&page=2&page_size=25",
    );
    expect(buildTransactionDetailPath("txn_demo_1")).toBe("/api/transactions/txn_demo_1");
    expect(
      buildRunClassificationPath({
        company_id: "company_demo",
        period_from: "2026-04-01",
        period_to: "2026-04-30",
      }),
    ).toBe("/api/classifications/run");
  });

  it("keeps pcg catalog requests on the api-prefixed adapter instead of demo fixtures", () => {
    // PCG 目录是分类页首屏必读数据；
    // 这里同时守护真实路径协议和源码不回退到 demo 数据源，避免首屏再次因为根路径 404 而空白。
    const source = readProjectFile("src/lib/transactions-api.ts");

    expect(buildPcgCategoriesPath("en-US")).toBe("/api/pcg-categories?locale=en-US");
    expect(source).toContain("requestJson");
    expect(source).not.toContain("workspace-demo-data");
    expect(source).not.toContain("catch");
  });

  it("reads and submits transaction-scoped manual allocation drafts", async () => {
    // AI 编辑注释：流水详情页的手工对账是单流水 allocation 编辑器，
    // 必须使用 transaction-scoped read/write endpoint；不能退回通用 allocation PUT，
    // 也不能再调用异步 match task。
    const draftResponse = {
      allocation_group_id: "allocation-group:manual:txn_demo_1",
      candidates: [],
      company_id: "company_demo",
      existing_lines: [],
      transaction_id: "txn_demo_1",
    };
    const allocationResponse = {
      allocation_group_id: "allocation-group:manual:txn_demo_1",
      company_id: "company_demo",
      items: [],
      reconciliation_status: "Partial_Match",
      status: "confirmed",
    };
    requestJsonMock.mockResolvedValueOnce(draftResponse).mockResolvedValueOnce(allocationResponse);

    expect(buildTransactionAllocationDraftPath("txn_demo_1")).toBe(
      "/api/reconciliation/transactions/txn_demo_1/allocation-draft",
    );
    expect(buildTransactionAllocationsPath("txn_demo_1")).toBe(
      "/api/reconciliation/transactions/txn_demo_1/allocations",
    );
    await expect(fetchTransactionAllocationDraft("txn_demo_1")).resolves.toBe(draftResponse);
    await expect(
      submitTransactionAllocations("txn_demo_1", {
        lines: [
          {
            allocated_amount_minor: 4550,
            allocation_direction: "outbound",
            approval_ticket_id: "approval_1",
            bank_transaction_id: "txn_demo_1",
            currency: "EUR",
          },
        ],
        reasoning: "Finance selected the approved ticket.",
      }),
    ).resolves.toBe(allocationResponse);

    expect(requestJsonMock).toHaveBeenNthCalledWith(
      1,
      "/api/reconciliation/transactions/txn_demo_1/allocation-draft",
    );
    expect(requestJsonMock).toHaveBeenNthCalledWith(2, "/api/reconciliation/transactions/txn_demo_1/allocations", {
      body: {
        lines: [
          {
            allocated_amount_minor: 4550,
            allocation_direction: "outbound",
            approval_ticket_id: "approval_1",
            bank_transaction_id: "txn_demo_1",
            currency: "EUR",
          },
        ],
        reasoning: "Finance selected the approved ticket.",
      },
      method: "PUT",
    });
    expect(JSON.stringify(requestJsonMock.mock.calls)).not.toContain("/api/reconciliation/match/tasks");
    expect(JSON.stringify(requestJsonMock.mock.calls)).not.toContain("/api/reconciliation/allocations");
  });

  it("submits manual transaction classification through the shared api adapter", async () => {
    const classificationResponse = {
      classification_status: "user_corrected",
      confidence: 1,
      pcg_code: "626",
      refreshed_report_artifact_ids: ["report_1"],
      source: "manual_correction",
      transaction_id: "txn_demo_1",
      version_no: 2,
    };
    requestJsonMock.mockResolvedValueOnce(classificationResponse);

    await expect(
      saveTransactionClassification("txn_demo_1", {
        apply_to_future: true,
        pcg_code: "626",
        reasoning: "Finance confirmed the telecom mapping for future repeats.",
      }),
    ).resolves.toBe(classificationResponse);

    expect(requestJsonMock).toHaveBeenCalledWith("/api/transactions/txn_demo_1/classify", {
      body: {
        apply_to_future: true,
        pcg_code: "626",
        reasoning: "Finance confirmed the telecom mapping for future repeats.",
      },
      method: "PUT",
    });
  });
});
