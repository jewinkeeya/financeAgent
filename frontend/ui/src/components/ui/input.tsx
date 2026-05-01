import * as React from "react";

import { cn } from "../../lib/utils";

type InputProps = React.InputHTMLAttributes<HTMLInputElement>;

// Input is the default text entry primitive. Pages should use this instead of
// reinventing control borders, radii, or focus states locally.
function Input({ className, ...props }: InputProps) {
  return (
    <input
      className={cn(
        "min-h-11 w-full rounded-control border border-line bg-panel px-3 text-sm text-ink outline-none transition-colors placeholder:text-muted focus:border-accent focus:ring-2 focus:ring-[color:var(--accent)]/20 disabled:cursor-not-allowed disabled:opacity-60",
        className,
      )}
      data-slot="input"
      {...props}
    />
  );
}

export { Input };
