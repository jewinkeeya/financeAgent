import { DEFAULT_LOCALE, LOCALE_COOKIE_NAME, type LocaleCode, isLocaleCode } from "./locales";
import { notifyLocalePreferenceChanged } from "./locale-events";

const ONE_YEAR_IN_SECONDS = 60 * 60 * 24 * 365;
export const LOCALE_STORAGE_KEY = "keeya_locale";

export function resolveLocalePreference(candidate: string | null | undefined): LocaleCode {
  return isLocaleCode(candidate) ? candidate : DEFAULT_LOCALE;
}

export function buildLocaleCookie(locale: LocaleCode) {
  return `${LOCALE_COOKIE_NAME}=${locale}; path=/; max-age=${ONE_YEAR_IN_SECONDS}; samesite=lax`;
}

export function readStoredLocalePreference(): LocaleCode {
  // locale 读取顺序固定为 localStorage -> cookie -> 默认 en-US。
  // 这样用户主动切换后的本地偏好优先级最高，而历史 cookie 仍能作为兼容兜底；
  // 两边都没有时稳定回退到 PRD 指定的英文第一公民默认值。
  const storedLocale = readLocaleFromLocalStorage();
  if (storedLocale) {
    return storedLocale;
  }

  const cookieLocale = readLocaleFromCookie();
  if (cookieLocale) {
    return cookieLocale;
  }

  return DEFAULT_LOCALE;
}

export function ensureLocalePreferencePersisted(candidate?: string | null | undefined): LocaleCode {
  // 首次进入应用时，默认 locale 不能只存在于当前内存里；
  // 这里会把解析后的 canonical locale 回写到 localStorage 和 cookie，
  // 让刷新、重开页面和后续请求头都能拿到同一份语言偏好。
  const locale = resolveLocalePreference(candidate ?? readStoredLocalePreference());
  persistLocalePreference(locale, false);
  return locale;
}

export function setLocalePreference(locale: LocaleCode) {
  persistLocalePreference(locale, true);
}

function persistLocalePreference(locale: LocaleCode, shouldNotify: boolean) {
  if (typeof window !== "undefined") {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
  }

  if (typeof document !== "undefined") {
    document.cookie = buildLocaleCookie(locale);
  }

  if (shouldNotify) {
    notifyLocalePreferenceChanged();
  }
}

function readLocaleFromLocalStorage(): LocaleCode | null {
  if (typeof window === "undefined") {
    return null;
  }

  const storedLocale = window.localStorage.getItem(LOCALE_STORAGE_KEY);
  return isLocaleCode(storedLocale) ? storedLocale : null;
}

function readLocaleFromCookie(): LocaleCode | null {
  if (typeof document === "undefined") {
    return null;
  }

  const cookieLocale = document.cookie
    .split(/;\s*/)
    .find((pair) => pair.startsWith(`${LOCALE_COOKIE_NAME}=`))
    ?.split("=")[1];

  return isLocaleCode(cookieLocale) ? cookieLocale : null;
}
