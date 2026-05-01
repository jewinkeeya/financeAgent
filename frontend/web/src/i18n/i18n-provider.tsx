import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import i18next from "i18next";
import { I18nextProvider, initReactI18next, useTranslation } from "react-i18next";

import { getMessagesForLocale } from "@/i18n/messages";
import { DEFAULT_LOCALE, type LocaleCode } from "@/i18n/locales";
import { ensureLocalePreferencePersisted, readStoredLocalePreference } from "@/i18n/locale-preference";
import { LOCALE_CHANGED_EVENT } from "@/i18n/locale-events";
import { createI18nFormatters } from "@/i18n/formatters";
import { type TranslationValues } from "@/i18n/translator";

const i18nextResources = {
  "en-US": { translation: getMessagesForLocale("en-US") },
  "fr-FR": { translation: getMessagesForLocale("fr-FR") },
};

// i18next 在模块加载时完成一次性初始化，语言初值直接读取本地持久化的 locale。
// 这样公开登录页首次渲染就能使用用户偏好语言，避免先闪一下默认英文再由 effect 切换。
void i18next.use(initReactI18next).init({
  fallbackLng: DEFAULT_LOCALE,
  interpolation: {
    escapeValue: false,
    prefix: "{",
    suffix: "}",
  },
  lng: readStoredLocalePreference(),
  resources: i18nextResources,
  returnEmptyString: false,
  returnNull: false,
});

type I18nContextValue = {
  locale: LocaleCode;
};

const I18nContext = createContext<I18nContextValue | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocale] = useState<LocaleCode>(() => readStoredLocalePreference());

  useEffect(() => {
    // 首次挂载时把解析后的 locale 回写到 localStorage/cookie，
    // 确保“默认英语也要落到用户本地”这个要求在没有任何历史偏好时同样成立；
    // 这里不广播事件，避免 mount 期间额外触发一次无意义的订阅回调。
    const persistedLocale = ensureLocalePreferencePersisted();
    setLocale((currentLocale) => (currentLocale === persistedLocale ? currentLocale : persistedLocale));
  }, []);

  useEffect(() => {
    function handleLocaleChanged() {
      setLocale(readStoredLocalePreference());
    }

    window.addEventListener(LOCALE_CHANGED_EVENT, handleLocaleChanged);
    return () => window.removeEventListener(LOCALE_CHANGED_EVENT, handleLocaleChanged);
  }, []);

  const value = useMemo<I18nContextValue>(() => ({ locale }), [locale]);

  useEffect(() => {
    document.documentElement.lang = locale;
    void i18next.changeLanguage(locale);
  }, [locale]);

  return (
    <I18nextProvider i18n={i18next}>
      <I18nContext.Provider value={value}>{children}</I18nContext.Provider>
    </I18nextProvider>
  );
}

export function useLocale() {
  return useI18n().locale;
}

export function useTranslations(namespace?: string) {
  useI18n();
  const { i18n, t } = useTranslation();

  return useCallback((key: string, values?: TranslationValues) => {
    // 业务层继续使用项目自己的 `useTranslations`，底层由 react-i18next
    // 负责语言切换和 catalog 解析。namespace key 优先，root key 回退，
    // 用来保留 settings display 复用 common/options 文案的现有调用方式。
    // AI 编辑注释：返回函数必须在 namespace、i18next 实例和底层 t 未变化时保持引用稳定；
    // Transactions 等页面会把它放进 effect 依赖，如果这里每次 render 都创建新函数，请求完成后的
    // 状态更新会再次触发列表加载，形成持续刷新 Transactions 数据接口的循环。
    const scopedKey = namespace ? `${namespace}.${key}` : key;
    const resolvedKey = namespace && !i18n.exists(scopedKey) && i18n.exists(key) ? key : scopedKey;

    return t(resolvedKey, values);
  }, [i18n, namespace, t]);
}

export function useI18nFormatters() {
  const locale = useLocale();

  return useMemo(() => createI18nFormatters(locale), [locale]);
}

function useI18n() {
  const context = useContext(I18nContext);

  if (!context) {
    throw new Error("i18n hooks must be used within I18nProvider");
  }

  return context;
}
