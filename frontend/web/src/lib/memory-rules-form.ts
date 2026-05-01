import type {
  MemoryRule,
  MemoryRuleListItem,
  MemoryRuleMutationRequest,
  MemoryRuleStatus,
} from "@/lib/memory-rules-api";

export type MemoryRuleDraft = {
  apply_to_future: boolean;
  confidence: string;
  counterparty_name: string;
  industry_type: string;
  pcg_code: string;
  reasoning: string;
};

export type MemoryRuleStatusFilter = "all" | MemoryRuleStatus;

export function createEmptyMemoryRuleDraft(): MemoryRuleDraft {
  return {
    apply_to_future: true,
    confidence: "1",
    counterparty_name: "",
    industry_type: "",
    pcg_code: "",
    reasoning: "",
  };
}

export function createMemoryRuleDraft(rule: MemoryRule): MemoryRuleDraft {
  return {
    apply_to_future: rule.apply_to_future,
    confidence: String(rule.confidence),
    counterparty_name: rule.counterparty_normalized,
    industry_type: rule.industry_type === "unknown" ? "" : rule.industry_type,
    pcg_code: rule.pcg_code,
    reasoning: rule.body,
  };
}

export function buildMemoryRulePayload(
  draft: MemoryRuleDraft,
): MemoryRuleMutationRequest {
  return {
    apply_to_future: draft.apply_to_future,
    confidence: normalizeConfidence(draft.confidence) ?? 1,
    counterparty_name: draft.counterparty_name.trim(),
    industry_type: draft.industry_type.trim() || null,
    pcg_code: draft.pcg_code.trim(),
    reasoning: draft.reasoning.trim() || null,
  };
}

export function isMemoryRuleDraftSubmittable(draft: MemoryRuleDraft) {
  return Boolean(
    draft.counterparty_name.trim()
      && draft.pcg_code.trim()
      && normalizeConfidence(draft.confidence) !== null,
  );
}

export function countMemoryRuleStatus(items: MemoryRuleListItem[]) {
  return items.reduce(
    (summary, item) => {
      summary.total += 1;

      if (item.status === "archived") {
        summary.archived += 1;
        return summary;
      }

      summary.active += 1;
      return summary;
    },
    { active: 0, archived: 0, total: 0 },
  );
}

export function filterMemoryRules(
  items: MemoryRuleListItem[],
  filters: {
    query: string;
    status: MemoryRuleStatusFilter;
  },
) {
  const normalizedQuery = filters.query.trim().toLowerCase();

  return sortMemoryRules(
    items.filter((item) => {
      if (filters.status !== "all" && item.status !== filters.status) {
        return false;
      }

      if (!normalizedQuery) {
        return true;
      }

      const searchableFields = [
        item.counterparty_normalized,
        item.description,
        item.industry_type,
        item.name,
        item.pcg_code,
        item.slug,
        item.tags.join(" "),
      ];

      return searchableFields.some((field) =>
        field.toLowerCase().includes(normalizedQuery),
      );
    }),
  );
}

export function sortMemoryRules(items: MemoryRuleListItem[]) {
  return [...items].sort(
    (left, right) => Date.parse(right.updated_at) - Date.parse(left.updated_at),
  );
}

function normalizeConfidence(rawValue: string) {
  const numericValue = Number(rawValue.trim());

  if (!Number.isFinite(numericValue)) {
    return null;
  }
  if (numericValue < 0 || numericValue > 1) {
    return null;
  }

  return numericValue;
}
