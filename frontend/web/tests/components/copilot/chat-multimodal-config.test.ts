import type { AuthSessionContext } from "@keeya/contracts";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  CHAT_ATTACHMENT_ACCEPT,
  CHAT_ATTACHMENT_MAX_SIZE_BYTES,
  createChatAttachmentsConfig,
} from "../../../src/components/copilot/chat-multimodal-config";

describe("chat multimodal configuration", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("enables CopilotKit attachments for finance intake formats", () => {
    const config = createChatAttachmentsConfig();

    expect(config.enabled).toBe(true);
    expect(config.maxSize).toBe(CHAT_ATTACHMENT_MAX_SIZE_BYTES);
    expect(config.accept).toBe(CHAT_ATTACHMENT_ACCEPT);
    expect(CHAT_ATTACHMENT_ACCEPT).toContain("image/*");
    expect(CHAT_ATTACHMENT_ACCEPT).toContain("application/pdf");
    expect(CHAT_ATTACHMENT_ACCEPT).toContain("text/csv");
    expect(CHAT_ATTACHMENT_ACCEPT).toContain("application/vnd.ms-excel");
    expect(CHAT_ATTACHMENT_ACCEPT).toContain("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");
    expect(CHAT_ATTACHMENT_ACCEPT).toContain(".ofx");
    expect(CHAT_ATTACHMENT_ACCEPT).toContain(".png");
    expect(CHAT_ATTACHMENT_ACCEPT).toContain(".xlsx");
    expect(CHAT_ATTACHMENT_ACCEPT).not.toContain("audio/*");
  });

  it("keeps image intake in the attachment accept list for native camera pickers", () => {
    expect(createChatAttachmentsConfig().accept?.split(",")).toContain("image/*");
  });

  it("uploads chat attachments as SourceFile records with auto dispatch metadata", async () => {
    vi.stubEnv("VITE_KEEYA_API_BASE_URL", "");
    vi.stubEnv("VITE_KEEYA_API_GATEWAY_PREFIX", "/finance-api");
    const observedRequests: Array<{
      body: unknown;
      headers: Headers;
      method: string | undefined;
      url: string;
    }> = [];
    const originalFetch = globalThis.fetch;
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      observedRequests.push({
        body: init?.body,
        headers: new Headers(init?.headers),
        method: init?.method,
        url: String(input),
      });
      return new Response(
        JSON.stringify({
          auto_dispatched_job: {
            job_id: "job_invoice_ocr_1",
            job_type: "invoice_ocr",
            task_state: "queued",
          },
          checksum: "sha256:demo",
          company_id: "company_demo",
          created_at: "2026-04-17T00:00:00Z",
          download_url: "/source-files/source_file_invoice_1/download",
          file_size: 9,
          idempotent_reused: false,
          mime_type: "application/pdf",
          source_channel: "desktop",
          source_file_id: "source_file_invoice_1",
          storage_key: "source-files/source_file_invoice_1.pdf",
        }),
        {
          headers: { "content-type": "application/json" },
          status: 201,
        },
      );
    }) as typeof fetch;

    try {
      const config = createChatAttachmentsConfig({
        authContext: buildAuthContext(),
      });
      const upload = await config.onUpload?.(
        new File(["demo file"], "阿里云3月发票.pdf", {
          type: "application/pdf",
        }),
      );

      expect(upload).toMatchObject({
        mimeType: "application/pdf",
        metadata: {
          auto_dispatched_job: {
            job_id: "job_invoice_ocr_1",
            job_type: "invoice_ocr",
            task_state: "queued",
          },
          filename: "阿里云3月发票.pdf",
          mime_type: "application/pdf",
          source_file_id: "source_file_invoice_1",
        },
        type: "data",
      });
      // 中文注释：聊天渲染层会按 `source.type === "data"` 自己补
      // `data:mime;base64,` 前缀；上传配置这里必须只返回原始 base64，
      // 否则图片和 PDF 预览都会被重复包一层 data URL 而无法显示。
      expect(upload?.value).toBe("ZGVtbyBmaWxl");
      expect(observedRequests).toHaveLength(1);
      expect(observedRequests[0]?.url).toContain("/source-files?");
      expect(observedRequests[0]?.url).toContain("source_channel=desktop");
      expect(observedRequests[0]?.method).toBe("POST");
      // 聊天附件会先进入 SourceFile 上传接口。中文文件名不能直接写入
      // Fetch header，必须以 ASCII 编码形式传输，再由后端还原。
      expect(observedRequests[0]?.headers.get("X-Keeya-Source-Filename")).toBe(
        "UTF-8''%E9%98%BF%E9%87%8C%E4%BA%913%E6%9C%88%E5%8F%91%E7%A5%A8.pdf",
      );
      expect(observedRequests[0]?.headers.get("Content-Type")).toBe(
        "application/pdf",
      );
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("rejects unsupported main chat files before calling the SourceFile upload endpoint", async () => {
    vi.stubEnv("VITE_KEEYA_API_BASE_URL", "");
    vi.stubEnv("VITE_KEEYA_API_GATEWAY_PREFIX", "/finance-api");
    const originalFetch = globalThis.fetch;
    const fetchSpy = vi.fn();
    globalThis.fetch = fetchSpy as unknown as typeof fetch;

    try {
      const config = createChatAttachmentsConfig({
        authContext: buildAuthContext(),
      });

      await expect(
        config.onUpload?.(
          new File(["plain text"], "notes.txt", {
            type: "text/plain",
          }),
        ),
      ).rejects.toThrow(
        "Main Chat only accepts PDF, CSV/OFX, XLS/XLSX, or PNG/JPEG/HEIC finance files.",
      );
      expect(fetchSpy).not.toHaveBeenCalled();
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it.each([
    {
      actorId: "user_employee_1",
      email: "employee@example.com",
      role: "employee" as const,
      sourceFileId: "source_file_employee_receipt",
    },
    {
      actorId: "user_department_head_1",
      email: "manager@example.com",
      role: "department_head" as const,
      sourceFileId: "source_file_department_head_receipt",
    },
    {
      actorId: "user_finance_1",
      email: "finance@example.com",
      role: "finance" as const,
      sourceFileId: "source_file_finance_receipt",
    },
  ])(
    "allows $role desktop attachments to reach the SourceFile upload endpoint",
    async ({ actorId, email, role, sourceFileId }) => {
      vi.stubEnv("VITE_KEEYA_API_BASE_URL", "");
      vi.stubEnv("VITE_KEEYA_API_GATEWAY_PREFIX", "/finance-api");
      const originalFetch = globalThis.fetch;
      const fetchSpy = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => {
        // 主聊天上传不再按员工、部门负责人或财务人员角色做前端预拦截；
        // 浏览器只负责把文件送到 SourceFile，最终权限仍以后端 AuthContext 为准。
        return new Response(
          JSON.stringify({
            checksum: `sha256:${role}-demo`,
            company_id: "company_demo",
            created_at: "2026-04-24T00:00:00Z",
            download_url: `/source-files/${sourceFileId}/download`,
            file_size: 9,
            idempotent_reused: false,
            mime_type: "application/pdf",
            source_channel: "desktop",
            source_file_id: sourceFileId,
            storage_key: `source-files/${sourceFileId}.pdf`,
          }),
          {
            headers: { "content-type": "application/json" },
            status: 201,
          },
        );
      });
      globalThis.fetch = fetchSpy as unknown as typeof fetch;

      try {
        const config = createChatAttachmentsConfig({
          authContext: buildAuthContext({
            actorId,
            email,
            role,
          }),
        });

        const upload = await config.onUpload?.(
          new File(["demo file"], "receipt.pdf", {
            type: "application/pdf",
          }),
        );

        expect(upload?.metadata).toMatchObject({
          filename: "receipt.pdf",
          source_file_id: sourceFileId,
        });
        expect(fetchSpy).toHaveBeenCalledTimes(1);
        expect(String(fetchSpy.mock.calls[0]?.[0])).toContain(`role=${role}`);
      } finally {
        globalThis.fetch = originalFetch;
      }
    },
  );
});

function buildAuthContext({
  actorId = "user_finance_1",
  email = "finance@example.com",
  role = "finance",
}: {
  actorId?: string;
  email?: string;
  role?: AuthSessionContext["actor"]["role"];
} = {}): AuthSessionContext {
  return {
    actor: {
      id: actorId,
      role,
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
      masking_policy: "partial_mask",
    },
    session: {
      channel: "desktop",
      id: {
        channel: "desktop",
        namespace: "local",
        opaque_id: `${actorId}-session`,
        raw: `web:desktop:${actorId}-session`,
        subject: actorId,
      },
      request_source: "chat",
      share_scope: null,
    },
    user: {
      email,
      id: actorId,
    },
  };
}
