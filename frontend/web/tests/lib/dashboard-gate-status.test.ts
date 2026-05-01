import { describe, expect, it } from "vitest";

import {
  buildDashboardGateStatusPath,
  getBlockingGateModules,
  getDashboardGateModuleLinks,
  getDashboardGateTone,
} from "../../src/lib/dashboard-gate-status";

describe("dashboard gate status api adapter", () => {
  it("uses the read-only backend dashboard gate endpoint", () => {
    expect(buildDashboardGateStatusPath()).toBe("/api/dashboard/gate-status");
  });

  it("treats any module FAIL as a blocking release gate", () => {
    const modules = {
      classification: { verdict: "PASS" },
      reporting: { verdict: "FAIL" },
      verifier_live: { verdict: "WARN" },
    } as const;

    expect(getBlockingGateModules(modules).map((item) => item[0])).toEqual(["reporting"]);
    expect(getDashboardGateTone("FAIL")).toBe("danger");
    expect(getDashboardGateTone("WARN")).toBe("warning");
    expect(getDashboardGateTone("PASS")).toBe("success");
  });

  it("uses backend blocking module drilldown links when available", () => {
    const modules = {
      reporting: { verdict: "FAIL", details_url: "/app/artifacts/reports" },
      verifier_live: { verdict: "WARN", details_url: "/app/dashboard#verifier_live" },
    } as const;

    expect(getDashboardGateModuleLinks(modules)).toEqual([
      ["reporting", "/app/artifacts/reports"],
      ["verifier_live", "/app/dashboard#verifier_live"],
    ]);
  });
});
