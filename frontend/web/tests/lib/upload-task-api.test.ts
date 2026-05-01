import type { AuthSessionContext } from "@keeya/contracts";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  DESKTOP_SOURCE_FILE_LIMIT_BYTES,
  pollTaskSummary,
  submitBankStatementParseTask,
  submitInvoiceOcrTask,
  uploadSourceFile,
  validateUploadFile,
} from "../../src/lib/upload-task-api";
import { storeSessionId, WEB_SESSION_STORAGE_KEY } from "../../src/lib/api-client";

const authContext = {
  actor: {
    id: "user_finance_1",
    is_current_node_actor: null,
    role: "finance",
    type: "user",
  },
  company: {
    id: "company_demo",
    name: "Demo Company",
  },
  permissions: {
    allowed_actions: ["ocr.confirm", "task.view_self"],
    data_scope: "company_all",
    llm_view_scope: "authorized_detail",
    masking_policy: "none",
  },
  session: {
    channel: "desktop",
    id: {
      channel: "desktop",
      namespace: "local",
      opaque_id: "user_finance_1",
      raw: "local:desktop:user_finance_1",
      subject: "user_finance_1",
    },
    request_source: "page_action",
    share_scope: null,
  },
  user: {
    email: "finance@example.com",
    id: "user_finance_1",
    name: "finance@example.com",
  },
} satisfies AuthSessionContext;

describe("upload task api", () => {
  beforeEach(() => {
    vi.stubGlobal("window", {
      clearTimeout,
      localStorage: createMemoryStorage(),
      setTimeout,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    globalThis.window.localStorage.removeItem(WEB_SESSION_STORAGE_KEY);
    vi.unstubAllGlobals();
  });

  it("uploads a raw SourceFile with auth mirror query and headers", async () => {
    storeSessionId("session-demo");
    const fetchMock = mockFetchOnce({
      checksum: "checksum-1",
      company_id: "company_demo",
      created_at: "2026-04-16T00:00:00Z",
      download_url: "/source-files/file_source_1/download",
      file_size: 32,
      idempotent_reused: false,
      mime_type: "application/pdf",
      original_filename: "voucher.pdf",
      source_channel: "desktop",
      source_file_id: "file_source_1",
      storage_key: "source_files/company_demo/file_source_1.pdf",
    });
    const file = new File(["%PDF-1.7"], "voucher.pdf", { type: "application/pdf" });

    const result = await uploadSourceFile({
      authContext,
      file,
    });

    expect(result.source_file_id).toBe("file_source_1");
    expect(result.original_filename).toBe("voucher.pdf");
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toContain("/source-files?");
    expect(String(url)).toContain("source_channel=desktop");
    expect(String(url)).toContain("actor_id=user_finance_1");
    expect(String(url)).toContain("role=finance");
    expect(String(url)).toContain("channel=desktop");
    expect(String(url)).toContain("company_id=company_demo");
    expect(init?.method).toBe("POST");
    expect(init?.body).toBe(file);
    const headers = new Headers(init?.headers);
    expect(headers.get("Content-Type")).toBe("application/pdf");
    expect(headers.get("X-Keeya-Source-Filename")).toBe("voucher.pdf");
    expect(headers.get("X-Keeya-Session-Id")).toBe("session-demo");
    expect(headers.get("X-Keeya-Local-Actor-Id")).toBeNull();
  });

  it("uploads employee desktop SourceFile requests instead of blocking them in the browser", async () => {
    const employeeDesktopContext = {
      ...authContext,
      actor: {
        ...authContext.actor,
        id: "user_employee_1",
        role: "employee",
      },
      session: {
        ...authContext.session,
        channel: "desktop",
      },
      user: {
        email: "employee@example.com",
        id: "user_employee_1",
        name: "employee@example.com",
      },
    } satisfies AuthSessionContext;
    const fetchMock = mockFetchOnce({
      checksum: "checksum-employee-receipt",
      company_id: "company_demo",
      created_at: "2026-04-24T00:00:00Z",
      download_url: "/source-files/file_employee_receipt/download",
      file_size: 32,
      idempotent_reused: false,
      mime_type: "application/pdf",
      original_filename: "receipt.pdf",
      source_channel: "desktop",
      source_file_id: "file_employee_receipt",
      storage_key: "source_files/company_demo/file_employee_receipt.pdf",
    });

    const result = await uploadSourceFile({
      authContext: employeeDesktopContext,
      file: new File(["%PDF-1.7"], "receipt.pdf", { type: "application/pdf" }),
    });

    expect(result.source_file_id).toBe("file_employee_receipt");
    const [url] = fetchMock.mock.calls[0];
    expect(String(url)).toContain("actor_id=user_employee_1");
    expect(String(url)).toContain("role=employee");
    expect(String(url)).toContain("channel=desktop");
  });

  it("submits invoice OCR after SourceFile upload with the accepted task fields", async () => {
    const fetchMock = mockFetchOnce({
      accepted: true,
      business_ref_id: "file_inv_1",
      business_ref_type: "source_file",
      context_summary: buildContextSummary("queued", "pending"),
      job_id: "job_invoice_1",
      job_type: "invoice_ocr",
      message: "invoice OCR task accepted",
      status: "accepted",
      task_state: "queued",
      verification_status: "pending",
    });

    const result = await submitInvoiceOcrTask({
      authContext,
      locale: "fr-FR",
      sourceFileId: "file_inv_1",
    });

    expect(result.job_id).toBe("job_invoice_1");
    expect(result.task_state).toBe("queued");
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toContain("/ocr/parse-invoice");
    expect(JSON.parse(String(init?.body))).toMatchObject({
      actor_id: "user_finance_1",
      channel: "desktop",
      company_id: "company_demo",
      locale: "fr-FR",
      role: "finance",
      source_channel: "desktop",
      source_file_id: "file_inv_1",
    });
  });

  it("uploads a voucher SourceFile before creating the invoice OCR task", async () => {
    const fetchMock = mockFetchSequence([
      buildSourceFileUploadPayload({
        mimeType: "image/png",
        sourceFileId: "file_voucher_flow_1",
      }),
      buildAcceptedTaskPayload({
        businessRefId: "file_voucher_flow_1",
        jobId: "job_invoice_flow_1",
        jobType: "invoice_ocr",
      }),
    ]);
    const file = new File(["png-bytes"], "voucher.png", { type: "image/png" });

    const sourceFile = await uploadSourceFile({ authContext, file });
    const task = await submitInvoiceOcrTask({
      authContext,
      locale: "fr-FR",
      sourceFileId: sourceFile.source_file_id,
    });

    expect(task.job_id).toBe("job_invoice_flow_1");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(String(fetchMock.mock.calls[0][0])).toContain("/source-files?");
    expect(String(fetchMock.mock.calls[1][0])).toContain("/ocr/parse-invoice");
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toMatchObject({
      source_file_id: "file_voucher_flow_1",
    });
  });

  it("submits bank statement parse without client file_text", async () => {
    const fetchMock = mockFetchOnce({
      accepted: true,
      business_ref_id: "file_stmt_1",
      business_ref_type: "source_file",
      context_summary: buildContextSummary("queued", "pending"),
      job_id: "job_statement_1",
      job_type: "bank_statement_parse",
      message: "bank statement parse task accepted",
      status: "accepted",
      task_state: "queued",
      verification_status: "pending",
    });

    await submitBankStatementParseTask({
      authContext,
      bankAccountId: "bank_demo_1",
      locale: "fr-FR",
      sourceFileId: "file_stmt_1",
    });

    const [_url, init] = fetchMock.mock.calls[0];
    const payload = JSON.parse(String(init?.body));
    expect(payload).toMatchObject({
      actor_id: "user_finance_1",
      bank_account_id: "bank_demo_1",
      channel: "desktop",
      company_id: "company_demo",
      locale: "fr-FR",
      role: "finance",
      source_channel: "desktop",
      source_file_id: "file_stmt_1",
    });
    // 银行流水解析的业务文本必须由后端从 SourceFile 派生。
    // 这个断言防止前端重新引入 `File.text()` 或页面缓存拼接，破坏审计边界。
    expect(payload).not.toHaveProperty("file_text");
    expect(payload).not.toHaveProperty("file_name");
    expect(payload).not.toHaveProperty("mime_type");
  });

  it("uploads a bank statement SourceFile before creating the parse task without client text", async () => {
    const fetchMock = mockFetchSequence([
      buildSourceFileUploadPayload({
        mimeType: "text/csv",
        sourceFileId: "file_statement_flow_1",
      }),
      buildAcceptedTaskPayload({
        businessRefId: "file_statement_flow_1",
        jobId: "job_statement_flow_1",
        jobType: "bank_statement_parse",
      }),
    ]);
    const file = new File(["Date,Description,Amount\n2026-01-01,Fee,-1.00\n"], "statement.csv", {
      type: "text/csv",
    });

    const sourceFile = await uploadSourceFile({ authContext, file });
    await submitBankStatementParseTask({
      authContext,
      bankAccountId: "bank_demo_1",
      locale: "fr-FR",
      sourceFileId: sourceFile.source_file_id,
    });

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(String(fetchMock.mock.calls[0][0])).toContain("/source-files?");
    expect(String(fetchMock.mock.calls[1][0])).toContain("/bank-statements/parse");
    const parsePayload = JSON.parse(String(fetchMock.mock.calls[1][1]?.body));
    expect(parsePayload).toMatchObject({
      bank_account_id: "bank_demo_1",
      source_file_id: "file_statement_flow_1",
    });
    expect(parsePayload).not.toHaveProperty("file_text");
    expect(parsePayload).not.toHaveProperty("file_name");
    expect(parsePayload).not.toHaveProperty("mime_type");
  });

  it("polls task summaries until a terminal state is returned", async () => {
    mockFetchSequence([
      {
        business_ref_id: "file_stmt_1",
        business_ref_type: "source_file",
        job_id: "job_statement_1",
        job_type: "bank_statement_parse",
        task_state: "running",
        verification_status: "pending",
      },
      {
        business_ref_id: "file_stmt_1",
        business_ref_type: "source_file",
        job_id: "job_statement_1",
        job_type: "bank_statement_parse",
        required_action_type: "mark_invalid",
        task_state: "requires_user_action",
        verification_status: "FAIL",
      },
    ]);

    const result = await pollTaskSummary({
      authContext,
      getDelayMs: () => 0,
      jobId: "job_statement_1",
      taskKind: "bank_statement",
    });

    expect(result.task_state).toBe("requires_user_action");
    expect(result.required_action_type).toBe("mark_invalid");
    expect(vi.mocked(fetch)).toHaveBeenCalledTimes(2);
  });

  it("rejects unsupported and oversized files before upload", () => {
    expect(validateUploadFile({ name: "statement.xlsx", size: 100, type: "" }, "bank_statement")).toMatchObject({
      ok: false,
      reason: "unsupported_format",
    });
    expect(validateUploadFile({ name: "invoice.xls", size: 100, type: "application/vnd.ms-excel" }, "voucher")).toEqual({
      ok: true,
    });
    expect(
      validateUploadFile(
        {
          name: "receipt.xlsx",
          size: 100,
          type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        },
        "voucher",
      ),
    ).toEqual({
      ok: true,
    });
    expect(
      validateUploadFile(
        { name: "large.csv", size: DESKTOP_SOURCE_FILE_LIMIT_BYTES + 1, type: "text/csv" },
        "bank_statement",
      ),
    ).toMatchObject({
      ok: false,
      reason: "file_too_large",
    });
    expect(validateUploadFile({ name: "invoice.png", size: 100, type: "image/png" }, "voucher")).toEqual({
      ok: true,
    });
  });
});

function buildContextSummary(taskState: string, verificationStatus: string) {
  return {
    actor_id: "user_finance_1",
    allowed_actions: ["ocr.confirm", "task.view_self"],
    channel: "desktop",
    company_id: "company_demo",
    locale: "fr-FR",
    module_hint: "ocr",
    role: "finance",
    source_channel: "desktop",
    task_state: taskState,
    verification_status: verificationStatus,
  };
}

function buildSourceFileUploadPayload({
  mimeType,
  sourceFileId,
}: {
  mimeType: string;
  sourceFileId: string;
}) {
  return {
    checksum: `checksum-${sourceFileId}`,
    company_id: "company_demo",
    created_at: "2026-04-16T00:00:00Z",
    download_url: `/source-files/${sourceFileId}/download`,
    file_size: 32,
    idempotent_reused: false,
    mime_type: mimeType,
    source_channel: "desktop",
    source_file_id: sourceFileId,
    storage_key: `source_files/company_demo/${sourceFileId}`,
  };
}

function buildAcceptedTaskPayload({
  businessRefId,
  jobId,
  jobType,
}: {
  businessRefId: string;
  jobId: string;
  jobType: string;
}) {
  return {
    accepted: true,
    business_ref_id: businessRefId,
    business_ref_type: "source_file",
    context_summary: buildContextSummary("queued", "pending"),
    job_id: jobId,
    job_type: jobType,
    message: "task accepted",
    status: "accepted",
    task_state: "queued",
    verification_status: "pending",
  };
}

function mockFetchOnce(payload: unknown) {
  const fetchMock = vi.fn().mockResolvedValue(buildJsonResponse(payload));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function mockFetchSequence(payloads: unknown[]) {
  const fetchMock = vi.fn();
  for (const payload of payloads) {
    fetchMock.mockResolvedValueOnce(buildJsonResponse(payload));
  }
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function buildJsonResponse(payload: unknown) {
  return new Response(JSON.stringify(payload), {
    headers: {
      "Content-Type": "application/json",
    },
    status: 200,
  });
}

function createMemoryStorage() {
  const values = new Map<string, string>();

  return {
    clear() {
      values.clear();
    },
    getItem(key: string) {
      return values.get(key) ?? null;
    },
    removeItem(key: string) {
      values.delete(key);
    },
    setItem(key: string, value: string) {
      values.set(key, value);
    },
  };
}
