export const LOCALE_CODES = ["en-US", "fr-FR"] as const;

export type LocaleCode = (typeof LOCALE_CODES)[number];

export const DEFAULT_LOCALE: LocaleCode = "en-US";
export const LOCALE_COOKIE_NAME = "keeya-locale";
// 后端语言标记统一沿用项目自定义 `X-Keeya-*` 头命名空间，
// 避免和未来可能接入的浏览器默认 `Accept-Language` 协商混在一起；
// 前端所有主动提交到后端的接口都应复用这一个常量，保证 header 名一致。
export const LOCALE_REQUEST_HEADER_NAME = "X-Keeya-Locale";

export function isLocaleCode(value: string | null | undefined): value is LocaleCode {
  return value === "en-US" || value === "fr-FR";
}
