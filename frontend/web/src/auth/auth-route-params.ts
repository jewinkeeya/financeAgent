export function readLoginEmailPrefill(searchParams: URLSearchParams) {
  // 中文注释：登录页优先尊重显式 `email` 参数；只有调用方没有给出明确邮箱时，
  // 才回退到 Teams manifest 带来的 `teams_login_hint`。这样 Teams Tab 可以直接
  // 预填成员邮箱，但普通 Web 登录入口不会被宿主 hint 覆盖。
  const explicitEmail = searchParams.get("email")?.trim();
  if (explicitEmail) {
    return explicitEmail;
  }

  const teamsLoginHint = searchParams.get("teams_login_hint")?.trim();
  return teamsLoginHint || undefined;
}

export function readPostLoginPath(
  searchParams: URLSearchParams,
  fallbackPath = "/app",
) {
  // 中文注释：登录回跳只允许站内绝对路径，防止 `next` 被拼成外链或协议相对地址。
  // 这既服务普通受保护页面，也保证 Teams Tab 把宿主 query 带进登录页后，
  // 登录成功仍能回到原始 `/teams/...` 路径；当没有合法 next 时，则先回到
  // workspace 根路径，再由 `/app` 入口按当前角色决定 Dashboard / Pending 等真实首页。
  const nextPath = searchParams.get("next")?.trim();
  if (!nextPath || !nextPath.startsWith("/") || nextPath.startsWith("//")) {
    return fallbackPath;
  }

  return nextPath;
}
