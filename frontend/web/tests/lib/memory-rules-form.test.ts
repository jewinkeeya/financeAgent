import { describe, expect, it } from "vitest";

import {
  countMemoryRuleStatus,
  createEmptyMemoryRuleDraft,
  filterMemoryRules,
  isMemoryRuleDraftSubmittable,
} from "@/lib/memory-rules-form";

const sampleItems = [
  {
    company_id: "company_demo",
    counterparty_normalized: "amazon ads",
    description: "Amazon Ads defaults to PCG 623400.",
    industry_type: "software_services",
    name: "Amazon Ads -> 623400",
    pcg_code: "623400",
    relative_path: "topics/rules/rule-amazon-ads.md",
    slug: "rule-amazon-ads",
    status: "active",
    tags: ["rules", "amazon"],
    updated_at: "2026-04-21T12:00:00Z",
  },
  {
    company_id: "company_demo",
    counterparty_normalized: "aws marketplace",
    description: "Archived fallback mapping.",
    industry_type: "unknown",
    name: "AWS Marketplace -> 606300",
    pcg_code: "606300",
    relative_path: "topics/rules/rule-aws-marketplace.md",
    slug: "rule-aws-marketplace",
    status: "archived",
    tags: ["rules", "aws"],
    updated_at: "2026-04-20T12:00:00Z",
  },
];

describe("memory rules form helpers", () => {
  it("builds a create draft with safe defaults for future reuse", () => {
    expect(createEmptyMemoryRuleDraft()).toEqual({
      apply_to_future: true,
      confidence: "1",
      counterparty_name: "",
      industry_type: "",
      pcg_code: "",
      reasoning: "",
    });
  });

  it("counts active and archived rules for the settings summary cards", () => {
    expect(countMemoryRuleStatus(sampleItems)).toEqual({
      active: 1,
      archived: 1,
      total: 2,
    });
  });

  it("filters rules by status and keyword across visible identity fields", () => {
    expect(
      filterMemoryRules(sampleItems, {
        query: "amazon",
        status: "all",
      }).map((item) => item.slug),
    ).toEqual(["rule-amazon-ads"]);

    expect(
      filterMemoryRules(sampleItems, {
        query: "",
        status: "archived",
      }).map((item) => item.slug),
    ).toEqual(["rule-aws-marketplace"]);
  });

  it("requires a counterparty and PCG code before enabling save", () => {
    expect(isMemoryRuleDraftSubmittable(createEmptyMemoryRuleDraft())).toBe(false);
    expect(
      isMemoryRuleDraftSubmittable({
        ...createEmptyMemoryRuleDraft(),
        counterparty_name: "Amazon Ads",
        pcg_code: "623400",
      }),
    ).toBe(true);
  });
});
