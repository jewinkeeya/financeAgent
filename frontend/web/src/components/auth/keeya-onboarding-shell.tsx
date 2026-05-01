import type { ReactNode } from "react";
import { cn } from "@keeya/ui";

import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import { setLocalePreference } from "@/i18n/locale-preference";
import { LOCALE_CODES, type LocaleCode } from "@/i18n/locales";

type KeeyaOnboardingShellProps = {
  eyebrow: string;
  title?: string;
  titleClassName?: string;
  subtitle?: string;
  subtitleClassName?: string;
  showLanguageSwitcher?: boolean;
  children: ReactNode;
};

export function KeeyaOnboardingShell({
  eyebrow,
  title = "Keeya",
  titleClassName = "text-3xl",
  subtitle,
  subtitleClassName = "text-sm",
  showLanguageSwitcher = true,
  children,
}: KeeyaOnboardingShellProps) {
  const t = useTranslations("auth.login");
  const resolvedSubtitle = subtitle ?? t("subtitle");

  // 登录、激活和公司初始化共用这一层品牌壳。用户已明确不需要额外 logo，
  // 因此品牌只保留文字标题，让白卡的视觉重心落在表单任务和语言选择上。
  return (
    <main className="relative min-h-screen overflow-x-hidden bg-page px-4 py-8 text-ink sm:px-8">
      <p className="sr-only">{eyebrow}</p>

      <section className="mx-auto flex min-h-[calc(100vh-4rem)] w-full min-w-0 max-w-[42rem] items-center justify-center py-6 sm:py-10">
        <div className="w-full min-w-0 rounded-[var(--radius-card)] bg-panel px-6 py-8 shadow-card sm:px-12 sm:py-12">
          <div className="flex w-full min-w-0 flex-col items-center text-center">
            <div className="w-full min-w-0 space-y-4">
              <h1 className={`${titleClassName} max-w-full break-words font-semibold tracking-normal text-[#232758]`}>
                {title}
              </h1>
              <p className={`${subtitleClassName} mx-auto w-full max-w-[19rem] break-words font-semibold text-[#7f8aa6] sm:max-w-[34rem]`}>
                {resolvedSubtitle}
              </p>
            </div>
          </div>

          <div className="mt-8 w-full min-w-0">{children}</div>

          {showLanguageSwitcher ? <AuthLanguageSwitcher /> : null}
        </div>
      </section>
    </main>
  );
}

function AuthLanguageSwitcher() {
  const locale = useLocale();
  const t = useTranslations();

  // 公开 auth 页面是新用户第一次进入产品的位置，语言选择不能只放在登录后的 Settings。
  // 这里保留同一条 locale cookie 写入路径，但把控件降级为卡片 footer，避免抢占主任务。
  return (
    <div className="mt-8 border-t border-[color:var(--line)] pt-5">
      <div className="flex flex-wrap items-center justify-center gap-3 text-xs font-bold text-[#4f5a78]">
        <svg aria-hidden="true" className="h-5 w-5 shrink-0 text-[#4f5a78]" fill="none" viewBox="0 0 24 24">
          <circle cx="12" cy="12" r="9" stroke="currentColor" strokeWidth="1.8" />
          <path
            d="M3.6 9h16.8M3.6 15h16.8M12 3c2.3 2.4 3.4 5.4 3.4 9S14.3 18.6 12 21M12 3C9.7 5.4 8.6 8.4 8.6 12s1.1 6.6 3.4 9"
            stroke="currentColor"
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth="1.8"
          />
        </svg>
        <div
          aria-label={t("auth.language.title")}
          className="inline-flex max-w-full flex-wrap items-center justify-center gap-1 rounded-md border border-[#dfe6f2] bg-[#f7f9fe] p-1"
          role="group"
        >
          {LOCALE_CODES.map((localeCode: LocaleCode) => {
            const active = localeCode === locale;

            return (
              <button
                aria-pressed={active}
                className={cn(
                  "rounded px-3 py-1.5 transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color:var(--brand-start)] focus-visible:ring-offset-1",
                  active ? "bg-[color:var(--brand-end)] text-white shadow-soft" : "text-[#4f5a78] hover:bg-white",
                )}
                key={localeCode}
                onClick={() => setLocalePreference(localeCode)}
                type="button"
              >
                {t(`settings.options.locale.${localeCode}`)}
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}

type OnboardingPanelProps = {
  children: ReactNode;
  className?: string;
};

export function OnboardingPanel({ children, className = "" }: OnboardingPanelProps) {
  // 外层 KeeyaOnboardingShell 已经提供唯一白色卡片边界；这里退回为内容容器，
  // 让表单、状态和 meta 信息共享同一卡片，避免认证页出现“卡片套卡片”的层级噪音。
  return (
    <div className={cn("min-w-0 w-full max-w-full", className)}>
      {children}
    </div>
  );
}

type PanelMetaProps = {
  label: string;
  text: string;
};

export function PanelMeta({ label, text }: PanelMetaProps) {
  // meta 行保持“图标 + 单行说明”，用于承接截图里的 Beta Access 风格；
  // 文案过长时允许自然换行，但默认不再用胶囊 badge 占据额外高度。
  return (
    <div className="mb-6 flex min-w-0 items-center gap-2 text-sm font-semibold text-[#4f5a78]">
      <svg aria-hidden="true" className="h-4 w-4 shrink-0 text-[color:var(--brand-start)]" fill="none" viewBox="0 0 16 16">
        <path
          d="M8 2.5 12.5 4v3.5c0 2.7-1.7 4.9-4.5 6-2.8-1.1-4.5-3.3-4.5-6V4L8 2.5Z"
          stroke="currentColor"
          strokeLinejoin="round"
          strokeWidth="1.5"
        />
        <path d="m6.2 8 1.2 1.2 2.4-2.7" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.5" />
      </svg>
      <span className="min-w-0 break-words">
        {label} · {text}
      </span>
    </div>
  );
}

type StatusTextProps = {
  kind: "idle" | "success" | "error";
  children: ReactNode;
};

export function StatusText({ kind, children }: StatusTextProps) {
  const className =
    kind === "success"
      ? "rounded-md border border-emerald-700 bg-emerald-50 px-3 py-2 text-sm font-semibold text-emerald-900"
      : kind === "error"
        ? "rounded-md border border-rose-700 bg-rose-50 px-3 py-2 text-sm font-semibold text-rose-950"
        : "text-sm font-semibold text-[#9aa4bd]";

  return <p className={className}>{children}</p>;
}
