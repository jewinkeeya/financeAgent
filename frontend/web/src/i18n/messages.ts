import type { AppMessages } from "./messages-types";
import type { LocaleCode } from "./locales";

import enMessages from "./messages/en";
import frMessages from "./messages/fr";

export const MESSAGE_CATALOG = {
  "en-US": enMessages,
  "fr-FR": frMessages,
} satisfies Record<LocaleCode, AppMessages>;

export function getMessagesForLocale(locale: LocaleCode): AppMessages {
  return MESSAGE_CATALOG[locale];
}
