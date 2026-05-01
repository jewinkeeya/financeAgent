import { createElement } from "react";

import { Icon, type IconifyIcon } from "@iconify/react/dist/offline";
import building2 from "@iconify-icons/lucide/building-2";
import checkCircle2 from "@iconify-icons/lucide/check-circle-2";
import chevronDown from "@iconify-icons/lucide/chevron-down";
import chevronRight from "@iconify-icons/lucide/chevron-right";
import edit from "@iconify-icons/lucide/edit";
import eye from "@iconify-icons/lucide/eye";
import eyeOff from "@iconify-icons/lucide/eye-off";
import globe2 from "@iconify-icons/lucide/globe-2";
import logOut from "@iconify-icons/lucide/log-out";
import save from "@iconify-icons/lucide/save";
import settings2 from "@iconify-icons/lucide/settings-2";
import user2 from "@iconify-icons/lucide/user-2";
import users from "@iconify-icons/lucide/users";

import { cn } from "@keeya/ui";

export const settingsIconNames = {
  companyInformation: "lucide:building-2",
  chevronDown: "lucide:chevron-down",
  chevronRight: "lucide:chevron-right",
  edit: "lucide:edit",
  hideSecret: "lucide:eye-off",
  language: "lucide:globe-2",
  logout: "lucide:log-out",
  memberManagement: "lucide:users",
  page: "lucide:settings-2",
  personalAccount: "lucide:user-2",
  save: "lucide:save",
  selectedLanguage: "lucide:check-circle-2",
  showSecret: "lucide:eye",
} as const;

type SettingsIconName = keyof typeof settingsIconNames;

const settingsIconMap: Record<SettingsIconName, IconifyIcon> = {
  companyInformation: building2,
  chevronDown,
  chevronRight,
  edit,
  hideSecret: eyeOff,
  language: globe2,
  logout: logOut,
  memberManagement: users,
  page: settings2,
  personalAccount: user2,
  save,
  selectedLanguage: checkCircle2,
  showSecret: eye,
};

type SettingsGlyphProps = {
  className?: string;
  name: SettingsIconName;
  size?: number;
};

export function SettingsGlyph({ className, name, size = 16 }: SettingsGlyphProps) {
  return createElement(Icon, {
    "aria-hidden": true,
    className: cn("shrink-0", className),
    height: size,
    icon: settingsIconMap[name],
    ssr: true,
    width: size,
  });
}
