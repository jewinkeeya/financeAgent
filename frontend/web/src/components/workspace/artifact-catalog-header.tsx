import type { ReactNode } from "react";

type ArtifactCatalogHeaderProps = {
  actions?: ReactNode;
  filters?: ReactNode;
  title: string;
};

export function ArtifactCatalogHeader({ actions, filters, title }: ArtifactCatalogHeaderProps) {
  return (
    <div className="space-y-5">
      {/* AI 编辑注释：Artifacts 各列表页的标题区需要统一成同一套工作台语言。
          顶级页面标题固定为 26px，并和 Dashboard/Pending/Approvals 共用“标题 + 右侧动作 + 工具行”结构，
          避免 Transactions、Invoices、Reports 各自维护不同的头部结构。 */}
      <section className="flex flex-col gap-3 xl:flex-row xl:items-center xl:justify-between">
        <h1 className="text-[26px] font-extrabold tracking-normal text-[color:var(--ink)]">{title}</h1>
        {actions ? <div className="flex flex-wrap items-center gap-2.5">{actions}</div> : null}
      </section>

      {filters ? <section className="flex flex-wrap gap-2.5">{filters}</section> : null}
    </div>
  );
}
