import { Navigate, useParams, useSearchParams } from "react-router-dom";

import { buildLegacyDesktopTaskRedirect } from "@/lib/task-inbox-routes";
import { NotFoundPage } from "@/pages/not-found-page";

export default function LegacyDesktopTaskRedirectPage() {
  const { id } = useParams();
  const [searchParams] = useSearchParams();

  if (!id) {
    return <NotFoundPage />;
  }

  // 中文注释：旧版桌面 deeplink 直接落在 `/tasks/{job_id}`。
  // 这里不保留旧页面壳，而是立即跳到新的 `/app/tasks/:id` 详情页，避免 Pending、
  // 历史通知和外部打开旧链接时再次触发“当前 workspace 不存在该页面”。
  return <Navigate replace to={buildLegacyDesktopTaskRedirect(id, searchParams)} />;
}
