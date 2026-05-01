import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";

import { cn } from "../../lib/utils";

// Badge variants map directly to the project's semantic status tokens so
// business states stay readable without introducing ad hoc status colors.
const badgeVariants = cva(
  "inline-flex min-h-7 items-center rounded-pill border px-3 text-xs font-extrabold transition-colors",
  {
    variants: {
      variant: {
        default: "border-line bg-panel text-muted",
        success: "border-success-soft bg-success-soft text-success-foreground",
        warning: "border-warning-soft bg-warning-soft text-warning-foreground",
        destructive: "border-danger-soft bg-danger-soft text-danger-foreground",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  },
);

type BadgeProps = React.ComponentProps<"span"> & VariantProps<typeof badgeVariants>;

function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant, className }))} data-slot="badge" {...props} />;
}

export { Badge, badgeVariants };
