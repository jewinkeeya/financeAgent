import { Badge } from "@keeya/ui";
import type { ReactNode } from "react";

type PageHeaderProps = {
  eyebrow: string;
  title: string;
  description: string;
  action?: ReactNode;
};

export function PageHeader({ action, description, eyebrow, title }: PageHeaderProps) {
  return (
    <header className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
      <div className="max-w-3xl space-y-3">
        <Badge>{eyebrow}</Badge>
        <div className="space-y-2">
          {/* AI 编辑注释：详情页和少数仍需要 eyebrow/description 的页面继续使用 PageHeader，
              但顶级标题字号必须和 ArtifactCatalogHeader、SettingsPageHeader 一致保持 26px。 */}
          <h1 className="text-[26px] font-extrabold tracking-normal text-[color:var(--ink)]">{title}</h1>
          <p className="max-w-3xl text-sm font-semibold leading-6 text-[color:var(--muted)]">{description}</p>
        </div>
      </div>
      {action ? <div className="flex shrink-0 items-center gap-3">{action}</div> : null}
    </header>
  );
}
