import { requestJson } from "@/lib/api-client";

export type DashboardGateVerdict = "PASS" | "WARN" | "FAIL";

export type DashboardGateModuleStatus = {
  verdict: DashboardGateVerdict;
  reason_code: string;
  source: string;
  refresh_cadence: string;
  ci_threshold: string;
  details_url?: string;
  metric?: Record<string, unknown>;
};

export type DashboardGateModuleSummary = {
  module: string;
  reason_code: string;
  details_url: string;
};

export type DashboardGateStatusResponse = {
  company_id: string;
  overall_verdict: DashboardGateVerdict;
  modules: Record<string, DashboardGateModuleStatus>;
  blocking_modules?: DashboardGateModuleSummary[];
  warning_modules?: DashboardGateModuleSummary[];
  aggregation_policy?: {
    fail: string;
    warn: string;
    pass: string;
  };
};

const DASHBOARD_GATE_STATUS_PATH = "/api/dashboard/gate-status";

export function buildDashboardGateStatusPath() {
  return DASHBOARD_GATE_STATUS_PATH;
}

export async function fetchDashboardGateStatus() {
  // AI 编辑注释：Dashboard gate 只读后端统一 gate endpoint，
  // 不能从 workspace demo 数据或前端缓存推导发布状态，避免 UI 自建一套门禁真相源。
  return requestJson<DashboardGateStatusResponse>(buildDashboardGateStatusPath());
}

export function getBlockingGateModules<T extends Pick<DashboardGateModuleStatus, "verdict">>(
  modules: Record<string, T>,
) {
  return Object.entries(modules).filter(([, moduleStatus]) => moduleStatus.verdict === "FAIL");
}

export function getDashboardGateTone(verdict: string) {
  if (verdict === "FAIL") {
    return "danger";
  }
  if (verdict === "WARN") {
    return "warning";
  }
  return "success";
}

export function getDashboardGateModuleLinks(
  modules: Record<string, Pick<DashboardGateModuleStatus, "verdict" | "details_url">>,
) {
  return Object.entries(modules)
    .filter(([, moduleStatus]) => Boolean(moduleStatus.details_url))
    .map(([moduleName, moduleStatus]) => [moduleName, moduleStatus.details_url as string] as const);
}
