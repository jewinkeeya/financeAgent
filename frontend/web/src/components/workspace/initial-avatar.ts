import { createElement, type CSSProperties } from "react";

import { cn } from "@keeya/ui";

type InitialAvatarDescriptor = {
  initial: string;
  style: CSSProperties;
};

type InitialAvatarProps = {
  className?: string;
  name: string;
  size?: number;
};

function getAvatarInitial(name: string) {
  const trimmed = name.trim();
  const firstCharacter = Array.from(trimmed)[0];

  if (!firstCharacter) {
    return "?";
  }

  return firstCharacter.toUpperCase();
}

function getAvatarSeed(initial: string) {
  if (/^[A-Z]$/.test(initial)) {
    return initial.codePointAt(0) ?? 0;
  }

  return initial.codePointAt(0) ?? 0;
}

export function getInitialAvatarDescriptor(name: string, size = 40): InitialAvatarDescriptor {
  const initial = getAvatarInitial(name);
  const seed = getAvatarSeed(initial);
  const hue = (seed * 29 + 125) % 360;
  const accentHue = (hue + 28) % 360;

  return {
    initial,
    style: {
      backgroundImage: `linear-gradient(135deg, hsl(${hue} 90% 64%) 0%, hsl(${accentHue} 88% 52%) 100%)`,
      boxShadow: "inset 0 1px 0 rgba(255, 255, 255, 0.22), 0 10px 24px rgba(15, 23, 42, 0.14)",
      fontSize: Math.max(12, Math.round(size * 0.42)),
      height: size,
      letterSpacing: "-0.03em",
      lineHeight: 1,
      width: size,
    },
  };
}

export function InitialAvatar({ className, name, size = 40 }: InitialAvatarProps) {
  const avatar = getInitialAvatarDescriptor(name, size);

  return createElement(
    "span",
    {
      "aria-hidden": true,
      className: cn("grid shrink-0 place-items-center rounded-full font-extrabold text-white", className),
      style: avatar.style,
    },
    avatar.initial,
  );
}
