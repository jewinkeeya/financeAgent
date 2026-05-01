import { createElement, type SVGProps } from "react";

import { cn } from "@keeya/ui";

type WorkspaceSettingsIconProps = SVGProps<SVGSVGElement>;

export function WorkspaceSettingsIcon({ className, ...props }: WorkspaceSettingsIconProps) {
  return createElement(
    "svg",
    {
      "aria-hidden": "true",
      className: cn("shrink-0", className),
      fill: "none",
      stroke: "currentColor",
      strokeLinecap: "round",
      strokeLinejoin: "round",
      strokeWidth: "2",
      viewBox: "0 0 24 24",
      ...props,
    },
    createElement("circle", { cx: "12", cy: "12", r: "3" }),
    createElement("path", {
      d: "M19 12a7 7 0 0 0-.1-1.2l2-1.5-2-3.4-2.4 1a7 7 0 0 0-2-1.2L14 3h-4l-.5 2.7a7 7 0 0 0-2 1.2l-2.4-1-2 3.4 2 1.5A7 7 0 0 0 5 12c0 .4 0 .8.1 1.2l-2 1.5 2 3.4 2.4-1a7 7 0 0 0 2 1.2L10 21h4l.5-2.7a7 7 0 0 0 2-1.2l2.4 1 2-3.4-2-1.5c.1-.4.1-.8.1-1.2Z",
    }),
  );
}
