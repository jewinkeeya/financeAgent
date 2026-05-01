import type { AuthSessionContext } from "@keeya/contracts";

import { type CompanyProfileSnapshot, type LocaleCode, type TeamSettingsSnapshot } from "@/lib/settings-api";

type LoadCompanySettingsPageDataArgs = {
  authContext: AuthSessionContext | null;
  fetchCompanyProfile: () => Promise<CompanyProfileSnapshot>;
  fetchTeamSettings: () => Promise<TeamSettingsSnapshot>;
};

export type CompanySettingsPageData = {
  companyProfile: CompanyProfileSnapshot;
  hasManagementAccess: boolean;
  teamError: string | null;
  teamSettings: TeamSettingsSnapshot | null;
};

export type PersonalAccountView = {
  email: string;
  name: string;
  role: string;
};

type ActorRole = AuthSessionContext["actor"]["role"];

const ROLE_LABELS = {
  "en-US": {
    department_head: "Department head",
    external_reviewer: "External reviewer",
    employee: "Employee",
    finance: "Finance",
    owner: "Company owner",
    system: "System",
  },
  "fr-FR": {
    department_head: "Responsable de departement",
    external_reviewer: "Relecteur externe",
    employee: "Employe",
    finance: "Finance",
    owner: "Proprietaire",
    system: "Systeme",
  },
} satisfies Record<LocaleCode, Partial<Record<ActorRole, string>>>;

export function canManageCompanySettings(authContext: AuthSessionContext | null) {
  // 当前产品把 company 页上的“编辑公司信息 / 配置 Teams / 同步成员”
  // 统一归到 `team.manage` 这一个管理动作下，避免前端再拼一套和后端不一致的
  // 权限组合。只要这里判断为 false，页面就必须退化为只读公司信息视图。
  return Boolean(authContext?.permissions.allowed_actions.includes("team.manage"));
}

export async function loadCompanySettingsPageData({
  authContext,
  fetchCompanyProfile,
  fetchTeamSettings,
}: LoadCompanySettingsPageDataArgs): Promise<CompanySettingsPageData> {
  // 公司信息是所有已登录成员都能看的基础数据，所以必须先单独加载。
  // 团队数据只在管理权限成立时才继续请求，这样普通成员访问 company 页时就不会
  // 被团队管理资源的 403 拖成整页错误。
  const companyProfile = await fetchCompanyProfile();
  const hasManagementAccess = canManageCompanySettings(authContext);

  if (!hasManagementAccess) {
    return {
      companyProfile,
      hasManagementAccess,
      teamError: null,
      teamSettings: null,
    };
  }

  try {
    const teamSettings = await fetchTeamSettings();
    return {
      companyProfile,
      hasManagementAccess,
      teamError: null,
      teamSettings,
    };
  } catch (error) {
    // 管理页上的 Teams 区域允许局部失败；只要公司信息已经拿到，
    // 就继续渲染只读/可编辑的公司区，并把团队错误留给页面局部提示与重试动作。
    return {
      companyProfile,
      hasManagementAccess,
      teamError: getErrorMessage(error),
      teamSettings: null,
    };
  }
}

export function buildPersonalAccountView(
  authContext: AuthSessionContext | null,
  locale: LocaleCode,
): PersonalAccountView {
  // 个人账户卡片不再依赖独立接口返回的 page-only payload，
  // 而是直接消费全局 `/auth/context` 已经恢复好的登录态。这样公司 profile
  // 接口就只承担 companies 表基础信息，用户姓名、邮箱、角色都由当前会话
  // 上下文即时派生；公司邀请码则必须走公司级接口返回，避免再把邀请码误挂
  // 到个人账户卡片上。
  const email = authContext?.user.email ?? "";
  const fallbackName = email || authContext?.user.id || "";
  return {
    email,
    name: authContext?.user.name ?? fallbackName,
    role: getRoleLabel(authContext?.actor.role, locale),
  };
}

function getErrorMessage(error: unknown) {
  return error instanceof Error ? error.message : null;
}

function getRoleLabel(role: ActorRole | undefined, locale: LocaleCode) {
  if (!role) {
    return locale === "fr-FR" ? "Role inconnu" : "Unknown role";
  }
  return ROLE_LABELS[locale][role] ?? role;
}
