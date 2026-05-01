import { getMessagesForLocale } from "@/i18n/messages";
import { type LocaleCode } from "@/i18n/locales";
import { type AppMessages } from "@/i18n/messages-types";

export type TranslationValues = Record<string, number | string>;

export type ProjectTranslator = (key: string, values?: TranslationValues) => string;

export function createTranslator(locale: LocaleCode, namespace?: string): ProjectTranslator {
  const messages = getMessagesForLocale(locale);

  return (key, values) => {
    // 非 React view model 不能调用 hook，但仍然必须走同一份消息目录。
    // 先尝试 namespace.key，再回落到 root key，用来兼容 settings 里复用 common 文案的模式。
    const scopedKey = namespace ? `${namespace}.${key}` : key;
    const scopedValue = getNestedMessage(messages, scopedKey);
    const rootValue = scopedValue === undefined && namespace ? getNestedMessage(messages, key) : scopedValue;
    const message = typeof rootValue === "string" ? rootValue : key;

    return interpolateMessage(message, values);
  };
}

export function getNestedMessage(messages: AppMessages, path: string) {
  return path.split(".").reduce<unknown>((current, segment) => {
    if (current && typeof current === "object" && segment in current) {
      return (current as Record<string, unknown>)[segment];
    }

    return undefined;
  }, messages);
}

export function interpolateMessage(message: string, values?: TranslationValues) {
  if (!values) {
    return message;
  }

  return Object.entries(values).reduce(
    (nextMessage, [key, value]) => nextMessage.replaceAll(`{${key}}`, String(value)),
    message,
  );
}
