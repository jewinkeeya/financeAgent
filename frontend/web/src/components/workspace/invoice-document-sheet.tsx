import { useEffect, useState } from "react";

import { requestBlob } from "@/lib/api-client";
import type { InvoiceDetailViewModel } from "@/lib/invoices-display";

type InvoiceDocumentSheetProps = {
  preview: InvoiceDetailViewModel["documentPreview"];
};

type PreviewBlobState =
  | { status: "error" }
  | { status: "loading" }
  | { src: string; status: "ready" };

export function InvoiceDocumentSheet({ preview }: InvoiceDocumentSheetProps) {
  const blobPreview = usePreviewBlobUrl(preview);

  if (preview.kind === "pdf") {
    if (blobPreview.status === "loading") {
      return <InvoiceDocumentPreviewSkeleton />;
    }

    if (blobPreview.status === "error") {
      return <InvoiceDocumentFileFallback preview={preview} />;
    }

    return (
      // AI 编辑注释：PDF 预览必须使用已鉴权 fetch 得到的 blob URL。
      // 直接把 `/source-files/{id}/download` 塞给 iframe/object 时，浏览器资源请求
      // 不会带 `X-Keeya-Session-Id`，右侧就会空白或 401。
      <object
        aria-label={preview.imageAlt}
        className="block h-[calc(100vh-6rem)] min-h-[360px] w-full rounded-[8px] border border-[rgba(189,204,234,0.52)] bg-white"
        data={blobPreview.src}
        type={preview.mimeType}
      />
    );
  }

  if (preview.kind === "file") {
    return <InvoiceDocumentFileFallback preview={preview} />;
  }

  if (blobPreview.status === "loading") {
    return <InvoiceDocumentPreviewSkeleton />;
  }

  if (blobPreview.status === "error") {
    return <InvoiceDocumentFileFallback preview={preview} />;
  }

  return (
    // AI 编辑注释：图片类凭证只展示原件本体；src 同样使用 blob URL，
    // 确保右侧预览请求和 JSON API 走同一套 session 鉴权。
    <img
      alt={preview.imageAlt}
      className="block h-auto max-h-[calc(100vh-6rem)] w-full rounded-[8px] border border-[rgba(189,204,234,0.52)] bg-white object-contain"
      src={blobPreview.src}
    />
  );
}

function usePreviewBlobUrl(preview: InvoiceDocumentSheetProps["preview"]): PreviewBlobState {
  const [blobState, setBlobState] = useState<PreviewBlobState>({ status: "loading" });

  useEffect(() => {
    if (preview.kind === "file") {
      setBlobState({ status: "error" });
      return;
    }

    let active = true;
    let objectUrl: string | null = null;

    setBlobState({ status: "loading" });

    async function loadPreviewBlob() {
      try {
        const blob = await requestBlob(preview.imageSrc);
        if (!active) {
          return;
        }

        objectUrl = URL.createObjectURL(blob);
        setBlobState({ src: objectUrl, status: "ready" });
      } catch {
        if (active) {
          setBlobState({ status: "error" });
        }
      }
    }

    void loadPreviewBlob();

    return () => {
      active = false;
      if (objectUrl !== null) {
        URL.revokeObjectURL(objectUrl);
      }
    };
  }, [preview.imageSrc, preview.kind]);

  return blobState;
}

function InvoiceDocumentFileFallback({ preview }: InvoiceDocumentSheetProps) {
  return (
    <div className="flex min-h-[360px] flex-col items-center justify-center gap-3 rounded-[8px] border border-[rgba(189,204,234,0.52)] bg-white px-5 text-center">
      {/* AI 编辑注释：无法内嵌预览的格式才退到文件信息。
          图片/PDF 永远优先走上方 blob 预览路径，避免把真实原件区域做成假占位。 */}
      <p className="text-sm font-extrabold uppercase tracking-[0.16em] text-[color:var(--muted)]">
        {preview.mimeType}
      </p>
      <p className="text-base font-semibold text-[color:var(--ink)]">{preview.fileName}</p>
    </div>
  );
}

function InvoiceDocumentPreviewSkeleton() {
  return (
    <div
      aria-hidden="true"
      className="min-h-[360px] animate-pulse rounded-[8px] border border-[rgba(189,204,234,0.52)] bg-[rgba(140,152,179,0.18)]"
    />
  );
}
