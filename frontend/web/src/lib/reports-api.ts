import type {
  ReportArtifactDetailResponseContract,
  ReportArtifactExportMetadataResponseContract,
  ReportExportFileContract,
  ReportArtifactListResponseContract,
  ReportGenerateRequestContract,
  ReportGenerateResponseContract,
} from "@keeya/contracts";

import { buildApiUrl, requestBlob, requestJson } from "@/lib/api-client";

const REPORTS_API_PREFIX = "/api/reports";
export const DEFAULT_REPORTS_PAGE_SIZE = 15;

export type ReportListQuery = {
  page?: number;
  pageSize?: number;
  reportType?: string | null;
};

function buildReportsApiPath(path = "") {
  // 报表相关接口全部挂在 FastAPI reporting router 的 `/api/reports`
  // 前缀下；这里集中维护前缀，避免列表、详情、导出和生成接口各自手写根路径，
  // 再次把浏览器请求发到 `/reports` 并触发 404。
  return `${REPORTS_API_PREFIX}${path}`;
}

export function buildReportsListPath(query: ReportListQuery = {}) {
  // Reports 列表必须显式携带分页参数；默认每页 15 条与页面分页栏一致。
  // `report_type=all` 不下发给后端，等效于读取当前公司全部未归档报表。
  const params = new URLSearchParams({
    page: String(query.page ?? 1),
    page_size: String(query.pageSize ?? DEFAULT_REPORTS_PAGE_SIZE),
  });
  if (query.reportType && query.reportType !== "all") {
    params.set("report_type", query.reportType);
  }
  return buildReportsApiPath(`?${params.toString()}`);
}

export function buildReportDetailPath(artifactId: string) {
  // 详情接口与列表属于同一 reporting router，
  // 前端必须保持 `/api/reports/{artifact_id}` 协议，不能绕过 `/api/reports` 根前缀。
  return buildReportsApiPath(`/${encodeURIComponent(artifactId)}`);
}

export function buildReportExportMetadataPath(artifactId: string) {
  // 导出元数据依赖同一个 artifact 主键空间，
  // 因此继续复用 `/api/reports/{artifact_id}/export`，避免下载前预取元数据时命中错误路由。
  return buildReportsApiPath(`/${encodeURIComponent(artifactId)}/export`);
}

export function buildReportExportFileDownloadPath(artifactId: string, exportId: string) {
  // 正式下载端点落在 export_files 主键空间，不再使用 legacy
  // `/export?format=pdf` 这类只能表达格式、不能表达具体文件版本的地址。
  return buildReportsApiPath(
    `/${encodeURIComponent(artifactId)}/export/files/${encodeURIComponent(exportId)}`,
  );
}

export function buildReportExportPrepareNowPath(artifactId: string) {
  // Reports 列表和详情页需要在用户点击下载时补齐实体文件；
  // prepare-now 仍走后端 export_prepare worker/checker，不让浏览器拼接或生成报表文件。
  return buildReportsApiPath(`/${encodeURIComponent(artifactId)}/export/prepare-now`);
}

export function buildReportArchivePath(artifactId: string) {
  // Reports 列表里的 Delete 是“归档隐藏”，仍然命中 artifact 主资源路径。
  // 后端负责把版本状态推进为 archived，并保留快照与审计轨迹。
  return buildReportDetailPath(artifactId);
}

export function buildReportOwnerReviewChecklistPath(artifactId: string) {
  // 老板端复核 checklist 是 reporting router 的只读附加端点；
  // 它只展示 checker 阻断项和建议动作，不提供任何绕过 finalize 的写入口。
  return buildReportsApiPath(`/${encodeURIComponent(artifactId)}/owner-review-checklist`);
}

export function buildReportGeneratePath(_payload: ReportGenerateRequestContract) {
  // 报表生成入口也必须落到 reporting router，
  // 这样生成动作、列表刷新和 artifact 详情才共享同一套后端契约。
  return buildReportsApiPath("/generate");
}

export async function fetchReports(query: ReportListQuery = {}) {
  // 报表列表页只读取 artifact 历史快照，筛选和分页都交给后端查询。
  // 前端不再从一页数据里二次筛选，避免某类报表在后续页时被误判为空。
  return requestJson<ReportArtifactListResponseContract>(buildReportsListPath(query));
}

export async function fetchReportDetail(artifactId: string) {
  return requestJson<ReportArtifactDetailResponseContract>(buildReportDetailPath(artifactId));
}

export async function fetchReportExportMetadata(artifactId: string) {
  return requestJson<ReportArtifactExportMetadataResponseContract>(
    buildReportExportMetadataPath(artifactId),
  );
}

export async function downloadReportExportFile(file: ReportExportFileContract) {
  if (!file.download_url) {
    throw new Error("report_export_download_url_missing");
  }
  if (!isReportExportFileDownloadUrl(file.download_url)) {
    throw new Error("report_export_download_url_invalid");
  }

  // 裸 a[href] 无法附带本项目的 X-Keeya-Session-Id，因此正式报表文件下载
  // 必须先把后端返回的 `/api/reports/...` 转成浏览器可访问的 finance-api 网关地址，
  // 再走统一 API client 取回 blob，避免 Vite 把未代理的 `/api` 当成前端 HTML 回退页。
  return requestBlob(resolveReportExportDownloadUrl(file.download_url));
}

export type ReportExportPrepareNowResponse = {
  job_id: string | null;
  task_state: string;
  verification_status: string;
  artifact_id: string;
  export_file: ReportExportFileContract | null;
  idempotent_reused: boolean;
  retry_attempted: boolean;
};

export async function prepareReportExportNow(artifactId: string, exportFormat: string) {
  return requestJson<ReportExportPrepareNowResponse>(buildReportExportPrepareNowPath(artifactId), {
    body: {
      export_format: exportFormat,
    },
    method: "POST",
  });
}

export async function archiveReportArtifact(artifactId: string) {
  return requestJson<{ artifact_id: string; status: string }>(buildReportArchivePath(artifactId), {
    method: "DELETE",
  });
}

function resolveReportExportDownloadUrl(downloadUrl: string) {
  if (/^https?:\/\//i.test(downloadUrl)) {
    return downloadUrl;
  }
  return buildApiUrl(downloadUrl);
}

export function hasReportExportFileDownloadUrl(file: ReportExportFileContract) {
  // AI 编辑注释：只有 `/export/files/{export_id}` 才是真正的二进制文件下载端点。
  // 旧 artifact 里曾保存 `/export?format=pdf` 这类导出元数据 URL，浏览器会把
  // JSON 元数据保存成 `.pdf`，因此所有下载入口都必须先用这个 helper 判定。
  return isReportExportFileDownloadUrl(file.download_url);
}

function isReportExportFileDownloadUrl(downloadUrl: string | null | undefined) {
  const normalizedUrl = downloadUrl?.trim();
  if (!normalizedUrl) {
    return false;
  }

  // 这里用固定 base 解析相对路径，等效于浏览器把 `/api/reports/...` 补成完整 URL。
  // 只看 pathname，避免 query/hash 影响“是否为实体文件端点”的判断。
  const pathname = readUrlPathname(normalizedUrl);
  return /\/api\/reports\/(?:preview\/)?[^/]+\/export\/files\/[^/]+\/?$/.test(pathname);
}

function readUrlPathname(downloadUrl: string) {
  try {
    return new URL(downloadUrl, "http://keeya.local").pathname;
  } catch {
    return downloadUrl.split(/[?#]/, 1)[0];
  }
}

export type ReportOwnerReviewChecklist = {
  artifact_id: string;
  checker_verdict: "PASS" | "WARN" | "FAIL";
  review_state: "pending_review" | "review_passed" | "marked_undeliverable";
  can_finalize_override: boolean;
  available_actions: string[];
  items: Array<{
    item_id: string;
    severity: "PASS" | "WARN" | "FAIL";
    code: string;
    message: string;
    available_actions: string[];
  }>;
};

export async function fetchReportOwnerReviewChecklist(artifactId: string) {
  return requestJson<ReportOwnerReviewChecklist>(buildReportOwnerReviewChecklistPath(artifactId));
}

export async function generateReportArtifact(payload: ReportGenerateRequestContract) {
  // 前端只负责把用户选择的期间/口径发给后端，
  // 模板路由、source mode 选择和 artifact 持久化全部继续以后端 reporting 主链为准。
  return requestJson<ReportGenerateResponseContract>(buildReportGeneratePath(payload), {
    body: payload,
    method: "POST",
  });
}
