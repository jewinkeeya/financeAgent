import { useTranslations } from "@/i18n/i18n-provider";

export default function TeamsAccessDeniedPage() {
  // 中文注释：这个页面只承接“Teams token 已验证，但无法匹配内部成员”的
  // 明确拒绝状态；文案继续走 i18n catalog，避免 Teams/Web 两端各自硬编码一套。
  const t = useTranslations("errors.teamsAccessDenied");

  return (
    <main className="grid min-h-screen place-items-center bg-[color:var(--page)] px-6 text-[color:var(--ink)]">
      <section className="max-w-lg space-y-4 text-center">
        <p className="text-sm font-extrabold uppercase tracking-[0.2em] text-[color:var(--muted)]">{t("eyebrow")}</p>
        <h1 className="text-4xl font-extrabold tracking-normal">{t("title")}</h1>
        <p className="text-sm font-semibold leading-6 text-[color:var(--muted)]">
          {t("description")}
        </p>
      </section>
    </main>
  );
}
