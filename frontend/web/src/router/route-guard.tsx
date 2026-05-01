import { Navigate, useLocation } from "react-router-dom";
import type { ReactNode } from "react";

import { hasActivationLocator } from "@/auth/activation-locator";
import { useAuth } from "@/auth/auth-provider";
import { useTranslations } from "@/i18n/i18n-provider";
import { detectBrowserClientPlatform } from "@/lib/copilot-client-platform";
import {
  canAccessRoute,
  isDesktopBlockedInvitationRoute,
  matchRouteAccessRule,
  toWebAuthContext,
} from "@/router/route-access";

export function RouteGuard({ children }: { children: ReactNode }) {
  const location = useLocation();
  const { authContext, status, teamsAutoAuthState } = useAuth();
  const rule = matchRouteAccessRule(location.pathname);
  const clientSurface = detectBrowserClientPlatform();
  const isBlockedDesktopInvitationRoute =
    clientSurface === "desktop" && isDesktopBlockedInvitationRoute(location.pathname);
  // Guard 的 loading 文案是所有受保护页面进入前的共享状态。
  // 放在 i18n provider 之后读取，可以保证刷新、直接打开深链和语言切换时提示一致。
  const t = useTranslations("errors");

  if (isBlockedDesktopInvitationRoute && status === "loading") {
    // 中文注释：Desktop 命中邀请/激活页时需要先等登录态恢复，再决定回登录页还是角色默认工作台。
    // 这样已登录用户从旧 Magic Link 或历史书签进入 Tauri 时，不会短暂渲染 Web-only 邀请页面。
    return <FullPageStatus message={t("checkingSession")} />;
  }

  if (rule?.access === "public" && !isBlockedDesktopInvitationRoute) {
    return <>{children}</>;
  }

  if (rule?.access === "activation") {
    return hasActivationLocator() ? <>{children}</> : <Navigate replace to={rule.redirectTo ?? "/activate"} />;
  }

  if (status === "loading") {
    return <FullPageStatus message={t("checkingSession")} />;
  }

  if (
    teamsAutoAuthState === "access_denied" &&
    location.pathname.startsWith("/teams") &&
    location.pathname !== "/teams/access-denied"
  ) {
    // 中文注释：Teams 外部用户不应该被继续兜回 `/login`。
    // 这里在 guard 层短路到专用拒绝页，让“自动登录失败”和“明确无权进入”
    // 两类状态保持可区分的产品语义。
    return <Navigate replace to="/teams/access-denied" />;
  }

  if (
    teamsAutoAuthState === "auth_unavailable" &&
    location.pathname.startsWith("/teams") &&
    location.pathname !== "/teams/auth-unavailable"
  ) {
    // 中文注释：这里承接“Teams 宿主里拿 token / bootstrap / consent 失败”这类
    // 可重试但不该落回 Web 登录页的状态。保持在 `/teams/*` 内部，才能符合
    // “Teams 里不出现登录/注册页面”的产品边界。
    return <Navigate replace to="/teams/auth-unavailable" />;
  }

  const decision = canAccessRoute(
    `${location.pathname}${location.search}`,
    authContext ? toWebAuthContext(authContext) : null,
    { clientSurface },
  );

  if (decision.status === "allowed") {
    return <>{children}</>;
  }

  if (decision.status === "requires_login") {
    return <Navigate replace to={decision.redirectTo} />;
  }

  return <Navigate replace to={decision.redirectTo} />;
}

function FullPageStatus({ message }: { message: string }) {
  return (
    <main className="grid min-h-screen place-items-center bg-[color:var(--page)] px-6 text-[color:var(--ink)]">
      <p className="text-sm font-extrabold text-[color:var(--muted)]">{message}</p>
    </main>
  );
}
