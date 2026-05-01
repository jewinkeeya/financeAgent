export function normalizeFinanceApiGatewayPrefix(configuredGatewayPrefix?: string | null) {
  const normalizedGatewayPrefix = (configuredGatewayPrefix ?? "").trim().replace(/\/+$/, "");

  if (!normalizedGatewayPrefix) {
    throw new Error(
      "Missing VITE_KEEYA_API_GATEWAY_PREFIX. Define it in frontend/web/.env, .env.local, .env.development, .env.sit, or .env.production when using the same-origin finance API gateway.",
    );
  }

  return normalizedGatewayPrefix.startsWith("/") ? normalizedGatewayPrefix : `/${normalizedGatewayPrefix}`;
}

// 部署层既可以显式把前端指向独立 API 域名，也可以保持同源 `/finance-api`
// 网关前缀。这里统一负责“显式配置优先，否则回落到同源网关”的规则，避免浏览器代码
// 和构建配置各自维护默认值。
export function resolveFinanceApiBaseUrl(
  configuredBaseUrl?: string | null,
  configuredGatewayPrefix?: string | null,
) {
  const normalizedConfiguredBaseUrl = (configuredBaseUrl ?? "").replace(/\/+$/, "");

  if (normalizedConfiguredBaseUrl) {
    return normalizedConfiguredBaseUrl;
  }

  return normalizeFinanceApiGatewayPrefix(configuredGatewayPrefix);
}

// 真正需要稳定的是“浏览器所有后端请求都必须先挂到 `/finance-api` 命名空间”，
// 而不是在前端再维护一份后端根路径目录。这里仅负责把相对路径标准化成以 `/` 开头的形态，
// 让新增后端接口时不需要同步修改前端白名单。
export function normalizeFinanceApiPath(path: string) {
  return path.startsWith("/") ? path : `/${path}`;
}

// 所有浏览器侧后端请求都统一补上 finance-api 前缀。
// 这样业务 API、CopilotKit runtime 和未来新增的后端入口都共享同一条网关规则，
// 但前端不再承担“列举后端有哪些根路径”的维护成本。
export function buildFinanceApiUrl(
  path: string,
  configuredBaseUrl?: string | null,
  configuredGatewayPrefix?: string | null,
) {
  const baseUrl = resolveFinanceApiBaseUrl(configuredBaseUrl, configuredGatewayPrefix);
  const normalizedPath = normalizeFinanceApiPath(path);
  return `${baseUrl}${normalizedPath}`;
}

// Vite dev proxy 与后续 Nginx 示例都需要同一条 rewrite 规则，
// 即把浏览器可见的 `/finance-api` 前缀去掉，再交给 FastAPI 的真实根路径处理。
// 这里把 rewrite 抽成共享函数，避免代理配置再次手写正则字符串。
export function stripFinanceApiGatewayPrefix(path: string, configuredGatewayPrefix?: string | null) {
  const gatewayPrefix = normalizeFinanceApiGatewayPrefix(configuredGatewayPrefix);
  const strippedPath =
    path === gatewayPrefix ? "/" : path.startsWith(`${gatewayPrefix}/`) ? path.slice(gatewayPrefix.length) : path;
  return strippedPath || "/";
}
