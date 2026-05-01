import { useSearchParams } from "react-router-dom";

import { readLoginEmailPrefill, readPostLoginPath } from "@/auth/auth-route-params";
import { EmailLoginForm } from "@/components/auth/email-login-form";

export default function LoginPage() {
  const [searchParams] = useSearchParams();

  // 登录页只承接“邮箱验证码”入口；Magic Link 仍保留在邀请/激活链路，
  // 避免登录页再次变成多模式选择器，偏离当前截图和 PRD06 的成员登录口径。
  return (
    <EmailLoginForm
      initialEmail={readLoginEmailPrefill(searchParams)}
      initialMagicLinkToken={searchParams.get("token") ?? undefined}
      nextPath={readPostLoginPath(searchParams)}
    />
  );
}
