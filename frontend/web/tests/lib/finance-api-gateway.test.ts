import { describe, expect, it } from "vitest";

import {
  normalizeFinanceApiGatewayPrefix,
  buildFinanceApiUrl,
  stripFinanceApiGatewayPrefix,
} from "../../src/lib/finance-api-gateway";

describe("finance api gateway", () => {
  it("normalizes the gateway prefix from env-style values", () => {
    // gateway 前缀现在来自 env，允许写成 `finance-api` 或 `/finance-api/`，
    // 但最终在代码里必须收敛成稳定的 `/finance-api` 形态。
    expect(normalizeFinanceApiGatewayPrefix("finance-api///")).toBe("/finance-api");
    expect(normalizeFinanceApiGatewayPrefix("/finance-api")).toBe("/finance-api");
  });

  it("uses the configured gateway prefix for every backend route family", () => {
    // 这里守护的不是后端有哪些根路径，而是“所有浏览器后端请求都先进入
    // env 指定的 gateway 命名空间”。只要入口统一，后端新增 `/reports` 之类的新路由时，
    // 前端就不需要再维护一份同步枚举。
    expect(buildFinanceApiUrl("/auth/context", "", "/finance-api")).toBe("/finance-api/auth/context");
    expect(buildFinanceApiUrl("/reports/export/prepare", "", "/finance-api")).toBe("/finance-api/reports/export/prepare");
  });

  it("rewrites the finance-api namespace back to FastAPI root paths", () => {
    // 浏览器看到的统一网关前缀必须在转发前被干净剥离；
    // 否则后端依然会收到 `/finance-api/auth/context` 这样的伪路径，造成 404。
    expect(stripFinanceApiGatewayPrefix("/finance-api/auth/context", "/finance-api")).toBe("/auth/context");
    expect(stripFinanceApiGatewayPrefix("/finance-api/copilotkit/info", "/finance-api")).toBe("/copilotkit/info");
  });

  it("rejects a missing gateway prefix configuration", () => {
    // 这里直接防止“项目里没有硬编码，但 env 也没配”的半成品状态。
    expect(() => normalizeFinanceApiGatewayPrefix("")).toThrowError(/VITE_KEEYA_API_GATEWAY_PREFIX/);
  });
});
