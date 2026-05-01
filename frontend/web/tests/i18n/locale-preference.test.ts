import { afterEach, beforeEach, describe, expect, it } from "vitest";

import {
  buildLocaleCookie,
  ensureLocalePreferencePersisted,
  LOCALE_STORAGE_KEY,
  readStoredLocalePreference,
  setLocalePreference,
} from "../../src/i18n/locale-preference";

type StorageState = Record<string, string>;

function createStorage(state: StorageState) {
  return {
    getItem(key: string) {
      return state[key] ?? null;
    },
    removeItem(key: string) {
      delete state[key];
    },
    setItem(key: string, value: string) {
      state[key] = value;
    },
  };
}

describe("locale preference", () => {
  const originalWindow = globalThis.window;
  const originalDocument = globalThis.document;

  beforeEach(() => {
    const storageState: StorageState = {};
    let cookieValue = "";

    Object.defineProperty(globalThis, "window", {
      configurable: true,
      value: {
        dispatchEvent() {
          return true;
        },
        localStorage: createStorage(storageState),
      },
    });

    Object.defineProperty(globalThis, "document", {
      configurable: true,
      value: {
        get cookie() {
          return cookieValue;
        },
        set cookie(value: string) {
          cookieValue = value;
        },
      },
    });
  });

  afterEach(() => {
    if (originalWindow === undefined) {
      Reflect.deleteProperty(globalThis, "window");
    } else {
      Object.defineProperty(globalThis, "window", {
        configurable: true,
        value: originalWindow,
      });
    }

    if (originalDocument === undefined) {
      Reflect.deleteProperty(globalThis, "document");
    } else {
      Object.defineProperty(globalThis, "document", {
        configurable: true,
        value: originalDocument,
      });
    }
  });

  it("stores the selected locale in both local storage and cookie", () => {
    // 这条用例守住新的持久化边界。
    // 语言偏好不能只靠 cookie 短暂存在；前端本地缓存也要保存同一份 canonical locale，
    // 这样刷新、重新打开应用和后续请求头组装都能读取到一致结果。
    setLocalePreference("fr-FR");

    expect(window.localStorage.getItem(LOCALE_STORAGE_KEY)).toBe("fr-FR");
    expect(document.cookie).toBe(buildLocaleCookie("fr-FR"));
  });

  it("prefers the persisted local locale and falls back to English", () => {
    // 用户要求默认英语数据落到本地，所以读取逻辑必须先看浏览器本地，
    // 没有任何持久化记录时，再稳定回落到 en-US，而不是依赖浏览器语言猜测。
    window.localStorage.setItem(LOCALE_STORAGE_KEY, "fr-FR");
    document.cookie = buildLocaleCookie("en-US");

    expect(readStoredLocalePreference()).toBe("fr-FR");

    window.localStorage.removeItem(LOCALE_STORAGE_KEY);
    document.cookie = "";

    expect(readStoredLocalePreference()).toBe("en-US");
  });

  it("persists English locally when no prior locale exists", () => {
    // 默认 locale 不能只停留在运行时内存里；
    // 首次进入应用时也要把 en-US 写回本地，后续请求层才能稳定带出同一个语言标记。
    const locale = ensureLocalePreferencePersisted(undefined);

    expect(locale).toBe("en-US");
    expect(window.localStorage.getItem(LOCALE_STORAGE_KEY)).toBe("en-US");
    expect(document.cookie).toBe(buildLocaleCookie("en-US"));
  });
});
