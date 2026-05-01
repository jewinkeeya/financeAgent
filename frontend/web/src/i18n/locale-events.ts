export const LOCALE_CHANGED_EVENT = "keeya-locale-changed";

export function notifyLocalePreferenceChanged() {
  if (typeof window === "undefined") {
    return;
  }

  window.dispatchEvent(new Event(LOCALE_CHANGED_EVENT));
}
