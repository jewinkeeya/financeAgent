import type { AppRole } from "@keeya/contracts";
import { Link, useSearchParams } from "react-router-dom";
import { Button } from "@keeya/ui";

import { useTranslations } from "@/i18n/i18n-provider";

const APP_ROLES: AppRole[] = ["employee", "department_head", "finance", "owner", "system"];

export function NoPermissionPage() {
  // 权限错误页是跨路由复用的产品状态，必须和正常页面共用 i18n 入口。
  // 后续新增角色或动作规则时，只需要扩展 query 协议和 i18n，不在页面硬编码文案。
  const t = useTranslations("errors.noPermission");
  const [searchParams] = useSearchParams();
  const currentRole = parseRole(searchParams.get("current_role"));
  const requiredRoles = parseRoleList(searchParams.get("required_roles"));
  const requiredAnyActions = parseList(searchParams.get("required_any_actions"));
  const requiredAllActions = parseList(searchParams.get("required_all_actions"));
  const hasPermissionDetail =
    currentRole !== null
    || requiredRoles.length > 0
    || requiredAnyActions.length > 0
    || requiredAllActions.length > 0;
  const navigationT = useTranslations("navigation");

  return (
    <main className="grid min-h-screen place-items-center bg-[color:var(--page)] px-6 text-[color:var(--ink)]">
      <section className="max-w-2xl space-y-4 text-center">
        <p className="text-sm font-extrabold uppercase tracking-[0.2em] text-[color:var(--muted)]">{t("eyebrow")}</p>
        <h1 className="text-4xl font-extrabold tracking-normal">{t("title")}</h1>
        <p className="text-sm font-semibold leading-6 text-[color:var(--muted)]">
          {t("description")}
        </p>
        {hasPermissionDetail ? (
          <section className="rounded-2xl border border-[color:var(--line)] bg-white p-4 text-left">
            {currentRole ? (
              <PermissionDetailRow
                label={t("currentRoleLabel")}
                value={t(`roleLabels.${currentRole}`)}
              />
            ) : null}
            {requiredRoles.length > 0 ? (
              <PermissionDetailRow
                label={t("requiredRolesLabel")}
                value={requiredRoles.map((role) => t(`roleLabels.${role}`)).join(" / ")}
              />
            ) : null}
            {requiredAnyActions.length > 0 ? (
              <PermissionDetailRow
                label={t("requiredAnyActionsLabel")}
                value={requiredAnyActions.join(", ")}
              />
            ) : null}
            {requiredAllActions.length > 0 ? (
              <PermissionDetailRow
                label={t("requiredAllActionsLabel")}
                value={requiredAllActions.join(", ")}
              />
            ) : null}
          </section>
        ) : null}
        <Button asChild>
          {/* AI 编辑注释：权限失败后的返回按钮不能再固定跳 Dashboard。
              统一回到 `/app` 后，才会由角色化 landing redirect 选择可访问首页，
              避免非 finance / owner 用户在无权限页与 Dashboard 之间循环。 */}
          <Link to="/app">{navigationT("workspaceHome")}</Link>
        </Button>
      </section>
    </main>
  );
}

function PermissionDetailRow({ label, value }: { label: string; value: string }) {
  return (
    <p className="text-sm font-semibold leading-7 text-[color:var(--ink)]">
      <span className="text-[color:var(--muted)]">{label}:</span>{" "}
      <span>{value}</span>
    </p>
  );
}

function parseList(value: string | null) {
  if (!value) {
    return [];
  }
  return value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

function parseRole(value: string | null): AppRole | null {
  if (!value) {
    return null;
  }
  const normalized = value.trim() as AppRole;
  return APP_ROLES.includes(normalized) ? normalized : null;
}

function parseRoleList(value: string | null) {
  return parseList(value).flatMap((item) => {
    const role = parseRole(item);
    return role ? [role] : [];
  });
}
