import { Link } from "react-router-dom";
import { Button } from "@keeya/ui";

import { useTranslations } from "@/i18n/i18n-provider";

export function NotFoundPage() {
  // 404 页面同样属于用户可见状态页，不能把英文 fallback 留在路由层。
  // 所有错误态统一走 errors namespace，便于后续补充更多语言和测试。
  const t = useTranslations("errors.notFound");

  return (
    <main className="grid min-h-screen place-items-center bg-[color:var(--page)] px-6 text-[color:var(--ink)]">
      <section className="max-w-lg space-y-4 text-center">
        <p className="text-sm font-extrabold uppercase tracking-[0.2em] text-[color:var(--muted)]">{t("eyebrow")}</p>
        <h1 className="text-4xl font-extrabold tracking-normal">{t("title")}</h1>
        <Button asChild variant="outline">
          <Link to="/">{t("backToIndex")}</Link>
        </Button>
      </section>
    </main>
  );
}
