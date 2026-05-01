import { useEffect, useState } from "react";
import { Navigate } from "react-router-dom";

import { ApprovalListContent } from "@/app/app/approvals/page";

export default function TeamsApprovalsPage() {
  const [detailHref, setDetailHref] = useState<string | null>(null);

  useEffect(() => {
    let active = true;

    async function resolveTeamsApprovalDeeplink() {
      if (typeof window === "undefined") {
        return;
      }
      try {
        const teams = await import("@microsoft/teams-js");
        await teams.app.initialize();
        const context = await teams.app.getContext();
        const subPageId = context.page?.subPageId?.trim();
        if (!active || !subPageId) {
          return;
        }
        // 中文注释：
        // Teams Bot deeplink 会先把用户带进 approvals tab，再把目标审批单 id
        // 放进 `subPageId`。这里直接把它翻译成现有详情路由，用户不会停在列表页
        // 进行第二次点击；普通打开 approvals tab 时则继续展示 canonical 列表页。
        setDetailHref(`/teams/approvals/${encodeURIComponent(subPageId)}`);
      } catch {
        // 中文注释：浏览器直开或 Teams SDK 暂时不可用时，列表页仍然是安全兜底。
      }
    }

    void resolveTeamsApprovalDeeplink();

    return () => {
      active = false;
    };
  }, []);

  // 中文注释：Teams Approvals 是 Teams 原生 tab，不使用桌面工作区的
  // Pending / Approvals 二级标签，避免在 Teams 内出现指向 `/app/pending`
  // 的桌面导航。列表内容仍复用 canonical approval read model。
  return detailHref ? <Navigate replace to={detailHref} /> : <ApprovalListContent />;
}
