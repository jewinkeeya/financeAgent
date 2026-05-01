import { lazy, Suspense, type ReactNode } from "react";
import { BrowserRouter, Navigate, Outlet, Route, Routes } from "react-router-dom";

import { AuthProvider, useAuth } from "@/auth/auth-provider";
import { I18nProvider, useTranslations } from "@/i18n/i18n-provider";
import { RouteGuard } from "@/router/route-guard";
import { getDefaultAppLandingPath, toWebAuthContext } from "@/router/route-access";

// 中文注释：app-router 同时服务 Web 和 Teams iframe。这里统一懒加载页面与 layout，
// 避免 Teams 只打开 tasks/settings 时也被迫下载和执行桌面端 copilot、artifacts 等页面代码。
const LoginPage = lazy(() => import("@/app/login/page"));
const ActivatePage = lazy(() => import("@/app/activate/page"));
const DemoInvitePage = lazy(() => import("@/app/demo/invite/page"));
const LegacyDesktopTaskRedirectPage = lazy(() => import("@/app/tasks/[id]/page"));
const AppWorkspaceLayout = lazy(() => import("@/app/app/layout"));
const MainChatPage = lazy(() => import("@/app/app/chat/page"));
const DashboardPage = lazy(() => import("@/app/app/dashboard/page"));
const PendingPage = lazy(() => import("@/app/app/pending/page"));
const DesktopTaskDetailPage = lazy(() => import("@/app/app/tasks/[id]/page"));
const ApprovalListPage = lazy(() => import("@/app/app/approvals/page"));
const ApprovalDetailPage = lazy(() => import("@/app/app/approvals/[id]/page"));
const InvoicesPage = lazy(() => import("@/app/app/artifacts/invoices/page"));
const InvoiceDetailPage = lazy(() => import("@/app/app/artifacts/invoices/[id]/page"));
const ReportsPage = lazy(() => import("@/app/app/artifacts/reports/page"));
const ReportDetailPage = lazy(() => import("@/app/app/artifacts/reports/[id]/page"));
const ReconciliationPage = lazy(() => import("@/app/app/artifacts/reconciliation/page"));
const PostingFlowPage = lazy(() => import("@/app/app/artifacts/posting-flow/page"));
const PostingFlowDetailPage = lazy(() => import("@/app/app/artifacts/posting-flow/[ticketId]/page"));
const TransactionsPage = lazy(() => import("@/app/app/artifacts/transactions/page"));
const TransactionDetailPage = lazy(() => import("@/app/app/artifacts/transactions/[id]/page"));
const AccountingProfilePage = lazy(() => import("@/app/app/settings/accounting-profile/page"));
const BankAccountsPage = lazy(() => import("@/app/app/settings/bank-accounts/page"));
const CompanySettingsPage = lazy(() => import("@/app/app/settings/company/page"));
const PcgSettingsPage = lazy(() => import("@/app/app/settings/pcg/page"));
const RulesManagementPage = lazy(() => import("@/app/app/settings/rules/page"));
const TeamsLayout = lazy(() => import("@/app/teams/layout"));
const TeamsAccessDeniedPage = lazy(() => import("@/app/teams/access-denied/page"));
const TeamsAuthUnavailablePage = lazy(() => import("@/app/teams/auth-unavailable/page"));
// 中文注释：Teams Personal Tab 这次补的是“审批单入口”，不是新做一套审批前端。
// 因此路由层只新增一个轻量 approvals tab 页面，并继续复用 workspace 现有的
// canonical 审批列表实现，避免 Web/Teams 两边的筛选、表头和 read model 再次分叉。
const TeamsApprovalsPage = lazy(() => import("@/app/teams/approvals/page"));
const TeamsApprovalDetailPage = lazy(() => import("@/app/teams/approvals/[id]/page"));
const TeamsSettingsPage = lazy(() => import("@/app/teams/settings/page"));
const TeamsTasksPage = lazy(() => import("@/app/teams/tasks/page"));
const TeamsTaskDetailPage = lazy(() => import("@/app/teams/tasks/[id]/page"));
const NoPermissionPage = lazy(() =>
  import("@/pages/no-permission-page").then((module) => ({ default: module.NoPermissionPage })),
);
const NotFoundPage = lazy(() =>
  import("@/pages/not-found-page").then((module) => ({ default: module.NotFoundPage })),
);

export function AppRouter() {
  return (
    <I18nProvider>
      <AuthProvider>
        <BrowserRouter>
          <RouteGuard>
            <Suspense fallback={<RouteModuleFallback />}>
              <Routes>
                <Route element={<DefaultAppLandingRedirect />} path="/" />
                <Route element={<LoginPage />} path="/login" />
                {/* 企业邀请校验和 company setup 统一由 /activate 的状态机承接，避免 Magic Link 入口二次校验。 */}
                <Route element={<ActivatePage />} path="/activate" />
                <Route element={<DemoInvitePage />} path="/demo/invite" />
                <Route element={<NoPermissionPage />} path="/no-permission" />
                {/* 兼容历史 `/tasks/{job_id}` deeplink，先重写到当前桌面详情页。 */}
                <Route element={<LegacyDesktopTaskRedirectPage />} path="/tasks/:id" />

                <Route element={<WorkspaceRouteLayout />} path="/app">
                  <Route element={<DefaultAppLandingRedirect />} index />
                  <Route element={<MainChatPage />} path="chat" />
                  <Route element={<DashboardPage />} path="dashboard" />
                  <Route element={<PendingPage />} path="pending" />
                  <Route element={<DesktopTaskDetailPage />} path="tasks/:id" />
                  <Route element={<ApprovalListPage />} path="approvals" />
                  <Route element={<ApprovalDetailPage />} path="approvals/:role/draft/:id" />
                  <Route element={<ApprovalDetailPage />} path="approvals/draft/:id" />
                  <Route element={<ApprovalDetailPage />} path="approvals/:role/:id" />
                  <Route element={<ApprovalDetailPage />} path="approvals/:id" />
                  <Route element={<InvoicesPage />} path="artifacts/invoices" />
                  <Route element={<InvoiceDetailPage />} path="artifacts/invoices/:id" />
                  <Route element={<ReportsPage />} path="artifacts/reports" />
                  <Route element={<ReportDetailPage />} path="artifacts/reports/:id" />
                  <Route element={<ReconciliationPage />} path="artifacts/reconciliation" />
                  <Route element={<PostingFlowPage />} path="artifacts/posting-flow" />
                  <Route element={<PostingFlowDetailPage />} path="artifacts/posting-flow/:ticketId" />
                  <Route element={<TransactionsPage />} path="artifacts/transactions" />
                  <Route element={<TransactionDetailPage />} path="artifacts/transactions/:id" />
                  <Route element={<AccountingProfilePage />} path="settings/accounting-profile" />
                  <Route element={<BankAccountsPage />} path="settings/bank-accounts" />
                  <Route element={<CompanySettingsPage />} path="settings/company" />
                  <Route element={<PcgSettingsPage />} path="settings/pcg" />
                  <Route element={<RulesManagementPage />} path="settings/rules" />
                </Route>

                <Route element={<TeamsRouteLayout />} path="/teams">
                  {/* 中文注释：Teams Personal App 的正式主入口已经回到 PRD 要求的 My Tasks。
                      这里保留 `/teams/dashboard` 旧 deeplink，只做无状态重定向，避免旧 manifest
                      或历史链接直接失效，同时不再暴露单独的 Teams dashboard 页面。 */}
                  <Route element={<Navigate replace to="/teams/tasks" />} index />
                  <Route element={<Navigate replace to="/teams/tasks" />} path="dashboard" />
                  <Route element={<TeamsAccessDeniedPage />} path="access-denied" />
                  <Route element={<TeamsAuthUnavailablePage />} path="auth-unavailable" />
                  {/* 中文注释：Approvals 作为独立 Teams tab 进入同一份审批列表，
                      让用户在 Teams 里直接看到和 Web 一致的审批入口，而不是只能先到
                      Tasks 再绕跳。审批详情继续复用 canonical approval detail 页面，
                      但承接到 `/teams/approvals/...`，避免 Teams Bot deeplink 把用户
                      送去浏览器外层的 desktop `/app/*` 路由。role 和 draft 仍只是路径语义，
                      不改变后端审批单主键。 */}
                  <Route element={<TeamsApprovalsPage />} path="approvals" />
                  <Route element={<TeamsApprovalDetailPage />} path="approvals/:role/draft/:id" />
                  <Route element={<TeamsApprovalDetailPage />} path="approvals/draft/:id" />
                  <Route element={<TeamsApprovalDetailPage />} path="approvals/:role/:id" />
                  <Route element={<TeamsApprovalDetailPage />} path="approvals/:id" />
                  <Route element={<TeamsSettingsPage />} path="settings" />
                  <Route element={<TeamsTasksPage />} path="tasks" />
                  <Route element={<TeamsTaskDetailPage />} path="tasks/:id" />
                </Route>

                <Route element={<NotFoundPage />} path="*" />
              </Routes>
            </Suspense>
          </RouteGuard>
        </BrowserRouter>
      </AuthProvider>
    </I18nProvider>
  );
}

function WorkspaceRouteLayout() {
  return (
    <AppWorkspaceLayout>
      <Outlet />
    </AppWorkspaceLayout>
  );
}

function TeamsRouteLayout() {
  return (
    <TeamsLayout>
      <Outlet />
    </TeamsLayout>
  );
}

function DefaultAppLandingRedirect() {
  const { authContext } = useAuth();

  if (!authContext) {
    return <Navigate replace to="/login" />;
  }

  // AI 编辑注释：`/` 与 `/app` 都不再默认跳 Dashboard 或公开索引页，而是读取
  // 当前 `/auth/context` 的角色与动作，统一落到角色安全的 workspace 首页。
  // 这样登录回跳、无权限页返回和手动访问根路径都会收敛到同一条 landing 逻辑。
  return <Navigate replace to={getDefaultAppLandingPath(toWebAuthContext(authContext))} />;
}

function RouteModuleFallback() {
  const t = useTranslations("common");

  return (
    <main className="grid min-h-screen place-items-center bg-[color:var(--page)] px-6 text-[color:var(--ink)]">
      <p className="text-sm font-extrabold text-[color:var(--muted)]">{t("loading")}</p>
    </main>
  );
}
