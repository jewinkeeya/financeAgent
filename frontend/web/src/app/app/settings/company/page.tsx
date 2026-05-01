"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLocale, useTranslations } from "@/i18n/i18n-provider";
import { Badge, Button, cn } from "@keeya/ui";

import { InitialAvatar } from "@/components/workspace/initial-avatar";
import { CompanySettingsDrawer } from "@/components/workspace/company-settings-drawer";
import { MemberManagementSection } from "@/components/workspace/member-management-section";
import { SettingsGlyph } from "@/components/workspace/settings-iconography";
import {
  SettingsPageShell,
  SettingsSectionAction,
  SettingsStatusPanel,
} from "@/components/workspace/settings-page-shell";
import { SettingsLogoutRow } from "@/components/workspace/settings-logout-row";
import {
  SETTINGS_ICON_ACCENT_CLASS_NAME,
  SETTINGS_OPTION_ACTIVE_CLASS_NAME,
  SETTINGS_OPTION_INACTIVE_CLASS_NAME,
  SETTINGS_PANEL_CLASS_NAME,
  SETTINGS_SECTION_TITLE_CLASS_NAME,
} from "@/components/workspace/settings-theme";
import { TeamMemberDrawer } from "@/components/workspace/team-member-drawer";
import { TeamsIntegrationDrawer } from "@/components/workspace/teams-integration-drawer";
import { useAuth } from "@/auth/auth-provider";
import { setLocalePreference } from "@/i18n/locale-preference";
import {
  buildPersonalAccountView,
  canManageCompanySettings,
} from "@/lib/company-settings-page-data";
import { canEditAccountingProfile } from "@/lib/accounting-profile-api";
import { canManageMemoryRules } from "@/lib/memory-rules-api";
import { buildSettingsDisplay } from "@/lib/settings-display";
import { getCompanyScaleLabel, resolveIndustrySelection } from "@/lib/company-taxonomy";
import { getTeamIntegrationStatusBadgeConfig } from "@/lib/team-integration-status";
import {
  fetchTeamBindingDiagnostics,
  type TeamBindingDiagnosticsIntegration,
} from "@/lib/team-binding-diagnostics-api";
import { buildMaskedTeamsSecretValue } from "@/lib/settings-secret-display";
import {
  createCompanyProfileDraft,
  createManualTeamMemberDraft,
  createTeamMember,
  createTeamMemberDraft,
  fetchCompanyProfile,
  fetchTeamSettings,
  type CompanyProfileSnapshot,
  type CompanyProfileUpdateRequest,
  type LocaleCode,
  type TeamMember,
  type TeamMemberCreateRequest,
  type TeamIntegrationUpdateRequest,
  type TeamMemberUpdateRequest,
  type TeamSettingsSnapshot,
  resyncTeamMembers,
  saveTeamIntegration,
  updateCompanyProfile,
  updateTeamMember,
} from "@/lib/settings-api";

type MemberDrawerMode = "create" | "edit";
type MemberDraft = TeamMemberCreateRequest | TeamMemberUpdateRequest;

export default function CompanySettingsPage() {
  const navigate = useNavigate();
  const { authContext, signOut } = useAuth();
  const locale = useLocale() as LocaleCode;
  const t = useTranslations("settings");
  const copy = buildSettingsDisplay(t);
  const hasManagementAccess = canManageCompanySettings(authContext);
  const hasAccountingProfileAccess = canEditAccountingProfile(authContext);
  const hasRulesManagementAccess = canManageMemoryRules(authContext);
  const personalAccount = useMemo(() => buildPersonalAccountView(authContext, locale), [authContext, locale]);
  const mountedRef = useRef(true);

  const [companyProfile, setCompanyProfile] = useState<CompanyProfileSnapshot | null>(null);
  const [integrationSummary, setIntegrationSummary] = useState<TeamBindingDiagnosticsIntegration | null>(null);
  const [teamSettings, setTeamSettings] = useState<TeamSettingsSnapshot | null>(null);
  const [companyLoading, setCompanyLoading] = useState(true);
  const [integrationLoading, setIntegrationLoading] = useState(false);
  const [teamLoading, setTeamLoading] = useState(false);
  const [companyError, setCompanyError] = useState<string | null>(null);
  const [integrationError, setIntegrationError] = useState<string | null>(null);
  const [teamError, setTeamError] = useState<string | null>(null);
  const [companyDrawerOpen, setCompanyDrawerOpen] = useState(false);
  const [integrationDrawerOpen, setIntegrationDrawerOpen] = useState(false);
  const [memberDrawerOpen, setMemberDrawerOpen] = useState(false);
  const [companyDraft, setCompanyDraft] = useState<CompanyProfileUpdateRequest | null>(null);
  const [memberDraft, setMemberDraft] = useState<MemberDraft | null>(null);
  const [memberDrawerMode, setMemberDrawerMode] = useState<MemberDrawerMode>("edit");
  const [selectedMemberId, setSelectedMemberId] = useState<string | null>(null);
  const [integrationDraft, setIntegrationDraft] = useState<TeamIntegrationUpdateRequest>(
    createTeamIntegrationDraft(null),
  );
  const [savingCompany, setSavingCompany] = useState(false);
  const [savingMember, setSavingMember] = useState(false);
  const [savingIntegration, setSavingIntegration] = useState(false);
  const [resyncing, setResyncing] = useState(false);
  // 中文注释：company 页的 Teams 区被拆成两个真相源。
  // `integrationSummary` 只负责摘要展示与抽屉预填值，来自诊断接口；
  // `teamSettings` 只负责成员列表与权限编辑，来自原团队快照接口。
  // 这样某一块失败时不会把另一块一起拖入错误态。
  const integrationUnavailable = integrationSummary?.integration_ready === false;
  const integrationUnavailableMessage = integrationUnavailable
    ? integrationSummary?.integration_block_reason ?? null
    : null;
  const connectionBadge = integrationSummary
    ? getTeamIntegrationStatusBadgeConfig(t, integrationSummary.connection_status)
    : null;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    void loadCompanySection();

    if (hasManagementAccess) {
      void loadIntegrationSection();
      void loadTeamSection();
      return;
    }

    setIntegrationLoading(false);
    setIntegrationSummary(null);
    setIntegrationError(null);
    setIntegrationDrawerOpen(false);
    setIntegrationDraft(createTeamIntegrationDraft(null));
    setTeamLoading(false);
    setTeamSettings(null);
    setTeamError(null);
  }, [authContext, hasManagementAccess, copy.errors.loadSettings, copy.errors.loadTeam]);

  const selectedMember = useMemo(
    () => teamSettings?.members.find((member) => member.id === selectedMemberId) ?? null,
    [selectedMemberId, teamSettings],
  );

  useEffect(() => {
    if (memberDrawerMode === "edit" && selectedMember && memberDrawerOpen) {
      setMemberDraft(createTeamMemberDraft(selectedMember));
    }
  }, [memberDrawerMode, memberDrawerOpen, selectedMember]);

  async function loadCompanySection() {
    setCompanyLoading(true);

    try {
      const nextCompanyProfile = await fetchCompanyProfile();

      if (!mountedRef.current) {
        return;
      }

      setCompanyProfile(nextCompanyProfile);
      setCompanyDraft(createCompanyProfileDraft(nextCompanyProfile));
      setCompanyError(null);
    } catch (fetchError) {
      if (!mountedRef.current) {
        return;
      }

      setCompanyProfile(null);
      setCompanyDraft(null);
      setCompanyError(getErrorMessage(fetchError, copy.errors.loadSettings));
    } finally {
      if (mountedRef.current) {
        setCompanyLoading(false);
      }
    }
  }

  async function loadTeamSection() {
    if (!hasManagementAccess) {
      return;
    }

    setTeamLoading(true);

    try {
      const nextTeamSettings = await fetchTeamSettings();

      if (!mountedRef.current) {
        return;
      }

      setTeamSettings(nextTeamSettings);
      setTeamError(null);
    } catch (fetchError) {
      if (!mountedRef.current) {
        return;
      }

      setTeamSettings(null);
      setTeamError(getErrorMessage(fetchError, copy.errors.loadTeam));
    } finally {
      if (mountedRef.current) {
        setTeamLoading(false);
      }
    }
  }

  async function loadIntegrationSection() {
    if (!hasManagementAccess) {
      return;
    }

    setIntegrationLoading(true);

    try {
      const snapshot = await fetchTeamBindingDiagnostics();

      if (!mountedRef.current) {
        return;
      }

      setIntegrationSummary(snapshot.integration);
      setIntegrationError(null);
    } catch (fetchError) {
      if (!mountedRef.current) {
        return;
      }

      setIntegrationSummary(null);
      setIntegrationError(getErrorMessage(fetchError, copy.errors.loadTeam));
    } finally {
      if (mountedRef.current) {
        setIntegrationLoading(false);
      }
    }
  }

  function openCompanyDrawer() {
    // 非管理者在 company 页只有只读视图，入口层直接阻断，
    // 避免以后有人只隐藏按钮却忘了函数分支，导致通过快捷键或残留引用误开抽屉。
    if (!hasManagementAccess || !companyProfile) {
      return;
    }

    setCompanyDraft(createCompanyProfileDraft(companyProfile));
    setCompanyDrawerOpen(true);
  }

  function openIntegrationDrawer() {
    if (!hasManagementAccess || !integrationSummary) {
      return;
    }

    // 中文注释：抽屉每次打开都重新从摘要快照生成草稿，
    // 保证管理员看到的是最新 tenant/client 元数据，同时 secret 字段始终为空，
    // 防止旧输入残留被误判为服务端已回填的敏感信息。
    setIntegrationDraft(createTeamIntegrationDraft(integrationSummary));
    setIntegrationDrawerOpen(true);
  }

  function openMemberDrawer(member: TeamMember) {
    if (!hasManagementAccess) {
      return;
    }

    setSelectedMemberId(member.id);
    setMemberDrawerMode("edit");
    setMemberDraft(createTeamMemberDraft(member));
    setMemberDrawerOpen(true);
  }

  function openManualMemberDrawer() {
    if (!hasManagementAccess) {
      return;
    }

    // AI 编辑注释：手动添加成员走独立 create 模式，不复用 selectedMember。
    // 这样保存时可以明确分流到 POST 创建接口，并避免把空 member 当成
    // “编辑某个待绑定 Teams 成员”的特殊状态。
    setSelectedMemberId(null);
    setMemberDrawerMode("create");
    setMemberDraft(createManualTeamMemberDraft());
    setMemberDrawerOpen(true);
  }

  function closeCompanyDrawer() {
    setCompanyDrawerOpen(false);
  }

  function closeIntegrationDrawer() {
    setIntegrationDrawerOpen(false);
    setIntegrationDraft(createTeamIntegrationDraft(integrationSummary));
  }

  function closeMemberDrawer() {
    setMemberDrawerOpen(false);
    setSelectedMemberId(null);
    setMemberDrawerMode("edit");
    setMemberDraft(null);
  }

  async function saveCompanySettings() {
    if (!hasManagementAccess || !companyProfile || !companyDraft) {
      return;
    }

    setSavingCompany(true);

    try {
      const nextCompany = await updateCompanyProfile(companyDraft);
      /**
       * 设置保存成功后，只需要把当前页表单状态切到最新快照。
       * 之前那条专门给聊天准备的 workspace context 已经移除，这里不再做额外同步请求。
       */
      setCompanyProfile(nextCompany);
      setCompanyDraft(createCompanyProfileDraft(nextCompany));
      setCompanyError(null);
      setCompanyDrawerOpen(false);
    } catch (saveError) {
      setCompanyError(getErrorMessage(saveError, copy.errors.saveCompany));
    } finally {
      setSavingCompany(false);
    }
  }

  function saveLanguage(locale: LocaleCode) {
    /**
     * 语言切换属于前端本地能力，必须先即时落到浏览器偏好里并马上生效，
     * 不能再被 settings 接口的成功或失败卡住。这里故意不再回写
     * `companyProfile/default_locale`，避免“个人语言切换”被后续保存公司资料时
     * 一并提交成公司级设置。
     */
    setLocalePreference(locale);
  }

  async function handleSaveIntegration() {
    if (!hasManagementAccess || !integrationSummary) {
      return;
    }
    if (integrationSummary.integration_ready === false) {
      return;
    }

    setSavingIntegration(true);

    try {
      const nextTeamSettings = await saveTeamIntegration(integrationDraft);
      const optimisticSummary = buildOptimisticIntegrationSummary({
        current: integrationSummary,
        draft: integrationDraft,
        nextConnectionStatus: nextTeamSettings.connection_status,
      });

      if (!mountedRef.current) {
        return;
      }

      setTeamSettings(nextTeamSettings);
      setTeamError(null);
      setIntegrationSummary(optimisticSummary);
      setIntegrationError(null);
      setIntegrationDrawerOpen(false);
      setIntegrationDraft(createTeamIntegrationDraft(optimisticSummary));

      try {
        const snapshot = await fetchTeamBindingDiagnostics();

        if (!mountedRef.current) {
          return;
        }

        setIntegrationSummary(snapshot.integration);
        setIntegrationDraft(createTeamIntegrationDraft(snapshot.integration));
      } catch (refreshError) {
        if (!mountedRef.current) {
          return;
        }

        setIntegrationError(getErrorMessage(refreshError, copy.errors.loadTeam));
      }
    } catch (saveError) {
      setIntegrationError(getErrorMessage(saveError, copy.errors.loadTeam));
    } finally {
      if (mountedRef.current) {
        setSavingIntegration(false);
      }
    }
  }

  async function handleResync() {
    if (!hasManagementAccess) {
      return;
    }
    if (integrationSummary?.integration_ready === false) {
      return;
    }

    setResyncing(true);

    try {
      const nextTeamSettings = await resyncTeamMembers();

      if (!mountedRef.current) {
        return;
      }

      setTeamSettings(nextTeamSettings);
      setTeamError(null);

      // 中文注释：resync 成功后成员列表和 integration 摘要都可能变化，
      // 尤其是 last_synced_at / connection_status，因此这里顺手刷新诊断摘要，
      // 保持“集成区动作 -> 集成区结果”在同一张卡里闭环。
      await loadIntegrationSection();
    } catch (resyncError) {
      setTeamError(getErrorMessage(resyncError, copy.errors.resyncTeam));
    } finally {
      if (mountedRef.current) {
        setResyncing(false);
      }
    }
  }

  async function saveMember() {
    if (!hasManagementAccess || !memberDraft) {
      return;
    }

    setSavingMember(true);

    try {
      const nextTeamSettings =
        memberDrawerMode === "create" && isTeamMemberCreateDraft(memberDraft)
          ? await createTeamMember(memberDraft)
          : selectedMember
            ? await updateTeamMember(selectedMember.id, memberDraft)
            : null;
      if (!nextTeamSettings) {
        return;
      }
      setTeamSettings(nextTeamSettings);
      setTeamError(null);
      setMemberDrawerOpen(false);
      setSelectedMemberId(null);
      setMemberDrawerMode("edit");
      setMemberDraft(null);
    } catch (saveError) {
      setTeamError(getErrorMessage(saveError, copy.errors.saveMember));
    } finally {
      setSavingMember(false);
    }
  }

  const displayedCompanyLocale = locale;

  return (
    <SettingsPageShell
      description={copy.companyPage.description}
      footer={
        <SettingsLogoutRow
          label={copy.logout.label}
          onClick={() => {
            void signOut().finally(() => navigate("/login", { replace: true }));
          }}
        />
      }
      title={copy.companyPage.title}
    >
      <section className={SETTINGS_PANEL_CLASS_NAME}>
        <div className="flex items-center gap-2">
          <SettingsGlyph className={SETTINGS_ICON_ACCENT_CLASS_NAME} name="personalAccount" />
          <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{copy.personalAccount.title}</h2>
        </div>
        <div className="mt-4 flex items-center gap-4">
          <InitialAvatar name={personalAccount.name} size={48} />
          <div>
            <p className="text-lg font-extrabold text-[color:var(--ink)]">{personalAccount.name}</p>
            <p className="text-sm font-medium text-[color:var(--muted)]">{personalAccount.email}</p>
          </div>
        </div>
        <div className="mt-5 divide-y divide-[color:var(--line)]">
          <SettingsRow label={copy.personalAccount.email} value={personalAccount.email} />
          <SettingsRow label={copy.personalAccount.role} value={personalAccount.role} />
        </div>
      </section>

      <section className={SETTINGS_PANEL_CLASS_NAME}>
        <div className="flex items-center justify-between gap-4">
          <div className="flex items-center gap-2">
            <SettingsGlyph className={SETTINGS_ICON_ACCENT_CLASS_NAME} name="companyInformation" />
            <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{copy.companyInformation.sectionTitle}</h2>
          </div>
          {hasManagementAccess && companyProfile ? (
            <SettingsSectionAction iconName="edit" label={copy.companyInformation.edit} onClick={openCompanyDrawer} />
          ) : null}
        </div>
        {companyProfile ? (
          <div className="mt-4 divide-y divide-[color:var(--line)]">
            <SettingsRow label={copy.companyInformation.companyName} value={companyProfile.company_name} />
            <SettingsRow
              label={copy.companyInformation.mainBusiness}
              value={getCompanyMainBusinessLabel(companyProfile.main_business_code, locale)}
            />
            <SettingsRow
              label={copy.companyInformation.companySize}
              value={getCompanyScaleLabel(companyProfile.company_scale_code, locale) || companyProfile.company_scale_code}
            />
            {companyProfile.activation_invite_code ? (
              <SettingsRow
                label={copy.personalAccount.inviteCode}
                value={companyProfile.activation_invite_code}
              />
            ) : null}
          </div>
        ) : (
          <div className="mt-4">
            <SettingsStatusPanel
              actionLabel={companyLoading ? undefined : copy.common.retry}
              message={companyLoading ? copy.common.loading : companyError ?? copy.errors.loadSettings}
              onAction={companyLoading ? undefined : () => void loadCompanySection()}
              tone={companyLoading ? "neutral" : "danger"}
            />
          </div>
        )}
      </section>

      {/* 中文注释：Accounting profile 是财务/管理设置，不是所有已登录用户的基础公司信息。
          普通员工在 company settings 里不应看到入口；财务和管理员仍可从这里进入专页操作。 */}
      {hasAccountingProfileAccess ? (
        <section className={SETTINGS_PANEL_CLASS_NAME}>
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                <SettingsGlyph className={SETTINGS_ICON_ACCENT_CLASS_NAME} name="page" />
                <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{t("accountingProfilePage.entryTitle")}</h2>
              </div>
              <p className="max-w-3xl text-sm font-medium leading-6 text-[color:var(--muted)]">
                {t("accountingProfilePage.entryDescription")}
              </p>
            </div>
            <Button onClick={() => navigate("/app/settings/accounting-profile")} type="button" variant="outline">
              {t("accountingProfilePage.openProfile")}
            </Button>
          </div>
        </section>
      ) : null}

      {/* 中文注释：规则库属于 memory runtime 的白盒管理面。
          finance 用户虽然未必具备 `team.manage`，但只要有 `memory.rule_write`
          就应该从 company settings 进入这个专页，因此入口不能塞进纯管理区块里。 */}
      {hasRulesManagementAccess ? (
        <section className={SETTINGS_PANEL_CLASS_NAME}>
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                <SettingsGlyph className={SETTINGS_ICON_ACCENT_CLASS_NAME} name="page" />
                <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{t("rulesPage.entryTitle")}</h2>
              </div>
              <p className="max-w-3xl text-sm font-medium leading-6 text-[color:var(--muted)]">
                {t("rulesPage.entryDescription")}
              </p>
            </div>
            <Button onClick={() => navigate("/app/settings/rules")} type="button" variant="outline">
              {t("rulesPage.openPage")}
            </Button>
          </div>
        </section>
      ) : null}

      {/* 从这里开始的管理扩展区只对 `team.manage` 用户开放。
          普通成员在 company 页只能查看公司摘要，不能编辑公司资料，也不会看到
          Teams 集成、成员同步和成员权限管理这些需要管理权限的入口。 */}
      {hasManagementAccess ? (
        <>
          <section className={SETTINGS_PANEL_CLASS_NAME}>
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <div className="space-y-2">
                <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{t("bankAccountsPage.entryTitle")}</h2>
                <p className="max-w-2xl text-sm font-medium leading-6 text-[color:var(--muted)]">
                  {t("bankAccountsPage.entryDescription")}
                </p>
              </div>
              <Button onClick={() => navigate("/app/settings/bank-accounts")} type="button" variant="outline">
                {t("bankAccountsPage.openPage")}
              </Button>
            </div>
          </section>

          <section className={SETTINGS_PANEL_CLASS_NAME}>
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <div className="space-y-2">
                <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{t("pcgPage.entryTitle")}</h2>
                <p className="max-w-2xl text-sm font-medium leading-6 text-[color:var(--muted)]">
                  {t("pcgPage.entryDescription")}
                </p>
              </div>
              <Button onClick={() => navigate("/app/settings/pcg")} type="button" variant="outline">
                {t("pcgPage.openCatalog")}
              </Button>
            </div>
          </section>

          <section className={SETTINGS_PANEL_CLASS_NAME}>
            <div className="flex flex-col gap-3 border-b border-[color:var(--line)] pb-4 sm:flex-row sm:items-start sm:justify-between">
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2">
                  <SettingsGlyph className={SETTINGS_ICON_ACCENT_CLASS_NAME} name="memberManagement" />
                  <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{copy.teamIntegration.title}</h2>
                  {connectionBadge ? <Badge variant={connectionBadge.variant}>{connectionBadge.label}</Badge> : null}
                </div>
                <p className="max-w-2xl text-sm font-medium leading-6 text-[color:var(--muted)]">
                  {copy.teamIntegration.description}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-3">
                <Button
                  disabled={
                    resyncing ||
                    savingIntegration ||
                    integrationLoading ||
                    teamLoading ||
                    !integrationSummary ||
                    integrationUnavailable ||
                    integrationSummary?.connection_status === "not_configured"
                  }
                  onClick={() => void handleResync()}
                  type="button"
                  variant="outline"
                >
                  {resyncing ? copy.teamPage.resyncing : copy.teamIntegration.resyncMembers}
                </Button>
                <SettingsSectionAction
                  disabled={savingIntegration || integrationLoading || integrationUnavailable || !integrationSummary}
                  iconName="edit"
                  label={copy.teamIntegration.edit}
                  onClick={openIntegrationDrawer}
                />
              </div>
            </div>

            {integrationError ? (
              <SettingsStatusPanel
                className="mt-4"
                actionLabel={copy.common.retry}
                message={integrationError}
                onAction={() => void loadIntegrationSection()}
              />
            ) : null}

            {integrationUnavailableMessage ? (
              <SettingsStatusPanel className="mt-4" message={integrationUnavailableMessage} tone="neutral" />
            ) : null}

            {integrationLoading && !integrationSummary ? (
              <SettingsStatusPanel className="mt-4" message={copy.common.loading} tone="neutral" />
            ) : null}

            {integrationSummary ? (
              <div className="mt-4 divide-y divide-[color:var(--line)]">
                <SettingsRow
                  label={copy.teamIntegration.tenantId}
                  value={integrationSummary.teams_tenant_id ?? copy.teamIntegration.notConfigured}
                />
                <SettingsRow
                  label={copy.teamIntegration.clientId}
                  value={integrationSummary.client_id ?? copy.teamIntegration.notConfigured}
                />
                <SettingsRow
                  label={copy.teamIntegration.clientSecret}
                  value={formatIntegrationSecret(integrationSummary, copy)}
                />
                <SettingsRow
                  label={copy.team.lastSynced}
                  value={integrationSummary.last_synced_at ?? copy.common.never}
                />
              </div>
            ) : null}
          </section>

          {teamSettings ? (
            <MemberManagementSection
              compact
              memberManagement={teamSettings}
              onAddMember={openManualMemberDrawer}
              onMemberAction={openMemberDrawer}
            />
          ) : (
            <section className={SETTINGS_PANEL_CLASS_NAME}>
              <div className="flex items-center gap-2">
                <SettingsGlyph className={SETTINGS_ICON_ACCENT_CLASS_NAME} name="memberManagement" />
                <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{copy.memberManagement.sectionTitle}</h2>
              </div>
              <div className="mt-4">
                <SettingsStatusPanel
                  actionLabel={teamLoading ? undefined : copy.common.retry}
                  message={teamLoading ? copy.common.loading : teamError ?? copy.errors.loadTeam}
                  onAction={teamLoading ? undefined : () => void loadTeamSection()}
                  tone={teamLoading ? "neutral" : "danger"}
                />
              </div>
            </section>
          )}
        </>
      ) : null}

      <section className={SETTINGS_PANEL_CLASS_NAME}>
        <div className="flex items-center gap-2">
          <SettingsGlyph className={SETTINGS_ICON_ACCENT_CLASS_NAME} name="language" />
          <h2 className={SETTINGS_SECTION_TITLE_CLASS_NAME}>{copy.language.title}</h2>
        </div>
        <div className="mt-4 grid gap-3">
          {copy.options.locale.map((option) => {
            const active = displayedCompanyLocale === option.value;

            return (
              <button
                className={cn(
                  "flex items-center justify-between rounded-[8px] border px-4 py-4 text-left transition",
                  active ? SETTINGS_OPTION_ACTIVE_CLASS_NAME : SETTINGS_OPTION_INACTIVE_CLASS_NAME,
                )}
                key={option.value}
                onClick={() => saveLanguage(option.value)}
                type="button"
              >
                <span className="text-base font-extrabold">{option.label}</span>
                {active ? (
                  <SettingsGlyph className="text-[color:var(--accent)]" name="selectedLanguage" size={20} />
                ) : (
                  <span className="h-5 w-5" />
                )}
              </button>
            );
          })}
        </div>
      </section>

      {hasManagementAccess ? (
        <CompanySettingsDrawer
          draft={companyDraft}
          open={companyDrawerOpen}
          saving={savingCompany}
          onChange={setCompanyDraft}
          onClose={closeCompanyDrawer}
          onSave={() => void saveCompanySettings()}
        />
      ) : null}

      {hasManagementAccess ? (
        <TeamsIntegrationDrawer
          draft={integrationDraft}
          hasStoredSecret={Boolean(integrationSummary?.secret_last_four)}
          open={integrationDrawerOpen}
          saving={savingIntegration}
          secretLastFour={integrationSummary?.secret_last_four ?? null}
          onChange={setIntegrationDraft}
          onClose={closeIntegrationDrawer}
          onSave={() => void handleSaveIntegration()}
        />
      ) : null}

      {hasManagementAccess ? (
        <TeamMemberDrawer
          draft={memberDraft}
          member={selectedMember}
          mode={memberDrawerMode}
          open={memberDrawerOpen}
          saving={savingMember}
          onChange={setMemberDraft}
          onClose={closeMemberDrawer}
          onSave={() => void saveMember()}
        />
      ) : null}
    </SettingsPageShell>
  );
}

function SettingsRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between gap-4 py-3">
      <span className="text-sm font-bold text-[color:var(--muted)]">{label}</span>
      <span className="text-sm font-extrabold text-[color:var(--ink)]">{value}</span>
    </div>
  );
}

function getLocalizedOptionLabel<T extends string>(
  options: Array<{ label: string; value: T }>,
  value: T,
  fallback: string,
) {
  return options.find((option) => option.value === value)?.label ?? fallback;
}

function getCompanyMainBusinessLabel(mainBusinessCode: string, locale: LocaleCode) {
  return resolveIndustrySelection(mainBusinessCode, locale).pathLabels.join(" / ") || mainBusinessCode;
}

function createTeamIntegrationDraft(
  integration: TeamBindingDiagnosticsIntegration | null,
): TeamIntegrationUpdateRequest {
  return {
    client_id: integration?.client_id ?? "",
    client_secret: "",
    teams_tenant_id: integration?.teams_tenant_id ?? "",
  };
}

function buildOptimisticIntegrationSummary({
  current,
  draft,
  nextConnectionStatus,
}: {
  current: TeamBindingDiagnosticsIntegration;
  draft: TeamIntegrationUpdateRequest;
  nextConnectionStatus: string;
}): TeamBindingDiagnosticsIntegration {
  return {
    ...current,
    client_id: draft.client_id,
    connection_status: nextConnectionStatus,
    secret_last_four: draft.client_secret.slice(-4) || current.secret_last_four,
    teams_tenant_id: draft.teams_tenant_id,
    updated_at: current.updated_at,
  };
}

function formatIntegrationSecret(
  integration: TeamBindingDiagnosticsIntegration,
  copy: ReturnType<typeof buildSettingsDisplay>,
) {
  const maskedSecretValue = buildMaskedTeamsSecretValue(integration.secret_last_four);

  if (maskedSecretValue) {
    return maskedSecretValue;
  }

  return integration.connection_status === "not_configured"
    ? copy.teamIntegration.notConfigured
    : copy.teamIntegration.storedSecurely;
}

function getErrorMessage(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}

function isTeamMemberCreateDraft(draft: MemberDraft): draft is TeamMemberCreateRequest {
  return "email" in draft && "name" in draft;
}
