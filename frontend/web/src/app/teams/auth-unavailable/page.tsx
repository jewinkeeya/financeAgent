import { useAuth } from "@/auth/auth-provider";
import { useTranslations } from "@/i18n/i18n-provider";

export default function TeamsAuthUnavailablePage() {
  // 中文注释：这个页面承接“Teams 宿主内 SSO 获取失败、管理员 consent 未完成、
  // 或 token/bootstrap 暂时不可用”这类可重试状态。它和 access-denied 不同：
  // 当前用户未被判定为外部成员，只是这一次没有拿到可用身份，因此文案要引导
  // 重新打开标签页或联系管理员，而不是误导用户去走 Web 登录注册。
  const { error } = useAuth();
  const t = useTranslations("errors.teamsAuthUnavailable");

  return (
    <main className="grid min-h-screen place-items-center bg-[color:var(--page)] px-6 text-[color:var(--ink)]">
      <section className="max-w-lg space-y-4 text-center">
        <p className="text-sm font-extrabold uppercase tracking-[0.2em] text-[color:var(--muted)]">
          {t("eyebrow")}
        </p>
        <h1 className="text-4xl font-extrabold tracking-normal">{t("title")}</h1>
        <p className="text-sm font-semibold leading-6 text-[color:var(--muted)]">
          {t("description")}
        </p>
        {error ? (
          <p className="break-words rounded-[8px] bg-white/80 px-3 py-2 text-left text-xs font-semibold leading-5 text-[color:var(--muted)]">
            {t("diagnosticLabel", { detail: error })}
          </p>
        ) : null}
      </section>
    </main>
  );
}
