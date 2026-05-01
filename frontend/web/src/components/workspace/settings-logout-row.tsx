import { createElement } from "react";

import { Button } from "@keeya/ui";

import { SettingsGlyph } from "@/components/workspace/settings-iconography";

type SettingsLogoutRowProps = {
  label: string;
  onClick: () => void;
};

export function SettingsLogoutRow({ label, onClick }: SettingsLogoutRowProps) {
  return createElement(
    "section",
    { className: "border-t border-[color:var(--line)] pt-4" },
    createElement(
      Button,
      {
        className:
          "w-full justify-start gap-3 border-rose-200 bg-white px-4 py-4 text-rose-600 shadow-sm hover:border-rose-300 hover:bg-rose-50 hover:text-rose-700",
        onClick,
        type: "button",
        variant: "outline",
      },
      createElement(
        "span",
        { className: "grid h-10 w-10 shrink-0 place-items-center rounded-[8px] bg-rose-50 text-rose-600 shadow-sm" },
        createElement(SettingsGlyph, { className: "text-rose-600", name: "logout", size: 18 }),
      ),
      createElement(
        "span",
        { className: "min-w-0 flex-1 text-left" },
        createElement("span", { className: "block text-base font-extrabold" }, label),
      ),
    ),
  );
}
