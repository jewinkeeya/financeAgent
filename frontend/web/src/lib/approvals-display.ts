type UnknownRecord = Record<string, unknown>;
export type ApprovalTerminalDecision = "approved" | "rejected";

export function formatApprovalLabel(value: string | null | undefined) {
  if (!value) {
    return "—";
  }
  return value.replaceAll("_", " ").replaceAll("-", " ");
}

export function formatApprovalCurrency(
  amountMinor: number | null | undefined,
  currency: string,
  locale: string,
) {
  if (amountMinor == null) {
    return "—";
  }
  return new Intl.NumberFormat(locale, {
    currency,
    style: "currency",
  }).format(amountMinor / 100);
}

export function formatIsoDateTime(value: string | null | undefined, locale: string) {
  if (!value) {
    return "—";
  }
  return new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

export function getApprovalTone(
  value: string | null | undefined,
  terminalDecision?: ApprovalTerminalDecision | null,
) {
  if (value === "closed" && terminalDecision === "approved") {
    return "success" as const;
  }
  if (value === "closed" && terminalDecision === "rejected") {
    return "destructive" as const;
  }
  if (value === "approved" || value === "archived") {
    return "success" as const;
  }
  if (value === "rejected") {
    return "destructive" as const;
  }
  return "warning" as const;
}

export function splitCommaSeparatedValues(value: string) {
  return value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

export function readWorkflowStringList(workflowContext: object | null | undefined, key: string) {
  const value = readWorkflowValue(workflowContext, key);
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

export function readWorkflowObjectList(workflowContext: object | null | undefined, key: string) {
  const value = readWorkflowValue(workflowContext, key);
  return Array.isArray(value)
    ? value.filter((item): item is UnknownRecord => Boolean(item) && typeof item === "object" && !Array.isArray(item))
    : [];
}

function readWorkflowValue(workflowContext: object | null | undefined, key: string) {
  return workflowContext && typeof workflowContext === "object"
    ? (workflowContext as UnknownRecord)[key]
    : undefined;
}
