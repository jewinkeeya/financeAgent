import { useEffect, type ReactNode } from "react";

import { TeamsShell } from "@/components/workspace/teams-shell";

export default function TeamsLayout({ children }: { children: ReactNode }) {
  useEffect(() => {
    prefetchTeamsRouteModules();
  }, []);

  return <TeamsShell>{children}</TeamsShell>;
}

function prefetchTeamsRouteModules() {
  // 中文注释：Teams 的顶部 tab 切换经常会触发 iframe 重新激活。
  // shell 已经出现后再后台预取相邻页面模块，能减少 Approvals / Tasks / Settings
  // 首次互切时等待 JS chunk 的空白感。
  void Promise.all([
    import("@/app/teams/approvals/page"),
    import("@/app/teams/settings/page"),
    import("@/app/teams/tasks/page"),
    import("@/app/teams/tasks/[id]/page"),
  ]).catch(() => undefined);
}
