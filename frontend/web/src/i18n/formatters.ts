import { DEFAULT_LOCALE, type LocaleCode } from "@/i18n/locales";

export type CurrencyCode = "EUR";

export type I18nFormatters = {
  currency: (amount: number, currency?: CurrencyCode) => string;
  dateTime: (value: string | Date) => string;
  dueDate: (value: string | Date) => string;
};

export function createI18nFormatters(locale: LocaleCode = DEFAULT_LOCALE): I18nFormatters {
  return {
    currency(amount, currency = "EUR") {
      // 金额格式是 PRD 明确要求的国际化口径，统一封装后禁止页面层
      // 自己写 `Intl.NumberFormat("en-US")`，避免法语环境继续显示英语格式。
      return new Intl.NumberFormat(locale, {
        currency,
        maximumFractionDigits: 2,
        minimumFractionDigits: 2,
        style: "currency",
      }).format(amount);
    },
    dateTime(value) {
      // 提交时间、更新时间和审计时间戳都应复用统一的日期时间格式，
      // 避免页面层把 “submitted at / due at” 分别写成不同的 Intl 配置。
      return new Intl.DateTimeFormat(locale, {
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        month: "short",
      }).format(new Date(value));
    },
    dueDate(value) {
      // Demo 当前只需要任务截止时间的短格式；如果后续需要财年、报表日期或
      // 审计时间戳，应在这里新增语义化 formatter，而不是在页面里散写 Intl。
      return new Intl.DateTimeFormat(locale, {
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        month: "short",
      }).format(new Date(value));
    },
  };
}
