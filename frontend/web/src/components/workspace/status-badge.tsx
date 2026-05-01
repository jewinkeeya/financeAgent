import { Badge } from "@keeya/ui";
import type { ReactNode } from "react";

import type { WorkItemPriority } from "@/lib/workspace-runtime";

type StatusBadgeProps = {
  tone?: "default" | "destructive" | "success" | "warning";
  children: ReactNode;
};

const priorityTone: Record<WorkItemPriority, StatusBadgeProps["tone"]> = {
  urgent: "destructive",
  high: "warning",
  normal: "default",
  low: "success",
};

export function StatusBadge({ children, tone = "default" }: StatusBadgeProps) {
  return <Badge variant={tone}>{children}</Badge>;
}

export function PriorityBadge({ priority }: { priority: WorkItemPriority }) {
  return <StatusBadge tone={priorityTone[priority]}>{priority}</StatusBadge>;
}
