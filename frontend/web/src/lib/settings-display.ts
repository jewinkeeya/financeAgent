import { INDUSTRY_TYPES, type IndustryType } from "@keeya/contracts";

import { LOCALE_CODES, type LocaleCode } from "../i18n/locales";
import { TEAM_MEMBER_ROLES, type TeamMemberRole } from "./settings-api";

export type SettingsTranslator = (key: string, values?: Record<string, string | number>) => string;

export type LocalizedOption<Value extends string> = {
  label: string;
  value: Value;
};

export type SettingsDisplay = {
  common: {
    cancel: string;
    close: string;
    loading: string;
    never: string;
    retry: string;
    save: string;
    saving: string;
  };
  companyInformation: {
    companyName: string;
    companySize: string;
    companySizeHint: string;
    edit: string;
    language: string;
    languageHint: string;
    mainBusiness: string;
    mainBusinessHint: string;
    sectionTitle: string;
  };
  companyDrawer: {
    cancel: string;
    description: string;
    chooseIndustryPath: string;
    selectCompanySize: string;
    industryCategory: string;
    industryClass: string;
    industryDivision: string;
    mainBusinessHint: string;
    selectIndustryCategory: string;
    selectIndustryClass: string;
    selectIndustryDivision: string;
    selectedPath: string;
    save: string;
    title: string;
  };
  language: {
    saving: string;
    selected: string;
    title: string;
  };
  logout: {
    label: string;
  };
  memberManagement: {
    addMember: string;
    actionBound: string;
    actionPending: string;
    bindingNoteBound: string;
    bindingNotePending: string;
    bindingStatus: string;
    boundMembers: string;
    description: string;
    editMember: string;
    managedInSettings: string;
    memberProfile: string;
    role: string;
    pendingMembers: string;
    sectionTitle: string;
    sourceLabel: string;
    syncLabel: string;
    totalMembers: string;
  };
  options: {
    bindingStatus: Array<LocalizedOption<"Bound" | "Pending">>;
    companyScale: Array<LocalizedOption<"1-10 employees (Micro)" | "11-50 employees" | "51-200 employees" | "200+ employees">>;
    industry: Array<LocalizedOption<IndustryType>>;
    locale: Array<LocalizedOption<LocaleCode>>;
    role: Array<LocalizedOption<TeamMemberRole>>;
  };
  page: {
    description: string;
    title: string;
  };
  companyPage: {
    description: string;
    title: string;
  };
  personalAccount: {
    email: string;
    inviteCode: string;
    role: string;
    title: string;
  };
  team: {
    bindingNoteBound: string;
    bindingNotePending: string;
    connectionStatus: string;
    description: string;
    lastSynced: string;
    syncRulesTitle: string;
    title: string;
  };
  teamDrawer: {
    bindingStatus: string;
    boundNote: string;
    cancel: string;
    createDescription: string;
    createTitle: string;
    description: string;
    editTitle: string;
    email: string;
    emailPlaceholder: string;
    pendingNote: string;
    name: string;
    namePlaceholder: string;
    role: string;
    roleHint: string;
    saveCreate: string;
    save: string;
    title: string;
  };
  teamPage: {
    description: string;
    resyncMembers: string;
    resyncing: string;
    title: string;
  };
  teamIntegration: {
    clientId: string;
    clientSecret: string;
    description: string;
    edit: string;
    editDescription: string;
    editTitle: string;
    hideSecret: string;
    keepCurrentSecret: string;
    notConfigured: string;
    resyncMembers: string;
    save: string;
    saving: string;
    secretHint: string;
    secretReplaceLabel: string;
    showSecret: string;
    storedSecurely: string;
    tenantId: string;
    title: string;
  };
  errors: {
    loadSettings: string;
    loadTeam: string;
    resyncTeam: string;
    saveCompany: string;
    saveMember: string;
  };
};

export function buildSettingsDisplay(t: SettingsTranslator): SettingsDisplay {
  return {
    common: {
      cancel: t("common.cancel"),
      close: t("common.close"),
      loading: t("common.loading"),
      never: t("common.never"),
      retry: t("common.retry"),
      save: t("common.save"),
      saving: t("common.saving"),
    },
    companyInformation: {
      companyName: t("companyInformation.companyName"),
      companySize: t("companyInformation.companySize"),
      companySizeHint: t("companyInformation.companySizeHint"),
      edit: t("companyInformation.edit"),
      language: t("companyInformation.language"),
      languageHint: t("companyInformation.languageHint"),
      mainBusiness: t("companyInformation.mainBusiness"),
      mainBusinessHint: t("companyInformation.mainBusinessHint"),
      sectionTitle: t("companyInformation.sectionTitle"),
    },
    companyDrawer: {
      cancel: t("companyDrawer.cancel"),
      description: t("companyDrawer.description"),
      chooseIndustryPath: t("companyDrawer.chooseIndustryPath"),
      selectCompanySize: t("companyDrawer.selectCompanySize"),
      industryCategory: t("companyDrawer.industryCategory"),
      industryClass: t("companyDrawer.industryClass"),
      industryDivision: t("companyDrawer.industryDivision"),
      mainBusinessHint: t("companyDrawer.mainBusinessHint"),
      selectIndustryCategory: t("companyDrawer.selectIndustryCategory"),
      selectIndustryClass: t("companyDrawer.selectIndustryClass"),
      selectIndustryDivision: t("companyDrawer.selectIndustryDivision"),
      selectedPath: t("companyDrawer.selectedPath"),
      save: t("companyDrawer.save"),
      title: t("companyDrawer.title"),
    },
    language: {
      saving: t("language.saving"),
      selected: t("language.selected"),
      title: t("language.title"),
    },
    logout: {
      label: t("logout.label"),
    },
    memberManagement: {
      addMember: t("memberManagement.addMember"),
      actionBound: t("memberManagement.actionBound"),
      actionPending: t("memberManagement.actionPending"),
      bindingNoteBound: t("memberManagement.bindingNoteBound"),
      bindingNotePending: t("memberManagement.bindingNotePending"),
      bindingStatus: t("memberManagement.bindingStatus"),
      boundMembers: t("memberManagement.boundMembers"),
      description: t("memberManagement.description"),
      editMember: t("memberManagement.editMember"),
      managedInSettings: t("memberManagement.managedInSettings"),
      memberProfile: t("memberManagement.memberProfile"),
      role: t("memberManagement.role"),
      pendingMembers: t("memberManagement.pendingMembers"),
      sectionTitle: t("memberManagement.sectionTitle"),
      sourceLabel: t("memberManagement.sourceLabel"),
      syncLabel: t("memberManagement.syncLabel"),
      totalMembers: t("memberManagement.totalMembers"),
    },
    options: {
      bindingStatus: [
        { label: t("options.bindingStatus.Bound"), value: "Bound" },
        { label: t("options.bindingStatus.Pending"), value: "Pending" },
      ],
      companyScale: [
        { label: t("options.companyScale.micro"), value: "1-10 employees (Micro)" },
        { label: t("options.companyScale.small"), value: "11-50 employees" },
        { label: t("options.companyScale.medium"), value: "51-200 employees" },
        { label: t("options.companyScale.large"), value: "200+ employees" },
      ],
      industry: INDUSTRY_TYPES.map((value) => ({
        label: t(`options.industry.${value}`),
        value,
      })),
      locale: LOCALE_CODES.map((value) => ({
        label: t(`options.locale.${value}`),
        value,
      })),
      // AI 编辑注释：Settings 成员治理只开放客户侧四个正式角色；
      // `system` 和 `external_reviewer` 虽然存在于全局 contract，但属于内部/分享身份，
      // 不能出现在企业成员编辑抽屉里。
      role: TEAM_MEMBER_ROLES.map((value) => ({
        label: t(`options.role.${value}`),
        value,
      })),
    },
    page: {
      description: t("page.description"),
      title: t("page.title"),
    },
    companyPage: {
      description: t("companyPage.description"),
      title: t("companyPage.title"),
    },
    personalAccount: {
      email: t("personalAccount.email"),
      inviteCode: t("personalAccount.inviteCode"),
      role: t("personalAccount.role"),
      title: t("personalAccount.title"),
    },
    team: {
      bindingNoteBound: t("team.bindingNoteBound"),
      bindingNotePending: t("team.bindingNotePending"),
      connectionStatus: t("team.connectionStatus"),
      description: t("team.description"),
      lastSynced: t("team.lastSynced"),
      syncRulesTitle: t("team.syncRulesTitle"),
      title: t("team.title"),
    },
    teamDrawer: {
      bindingStatus: t("teamDrawer.bindingStatus"),
      boundNote: t("teamDrawer.boundNote"),
      cancel: t("teamDrawer.cancel"),
      createDescription: t("teamDrawer.createDescription"),
      createTitle: t("teamDrawer.createTitle"),
      description: t("teamDrawer.description"),
      editTitle: t("teamDrawer.editTitle"),
      email: t("teamDrawer.email"),
      emailPlaceholder: t("teamDrawer.emailPlaceholder"),
      name: t("teamDrawer.name"),
      namePlaceholder: t("teamDrawer.namePlaceholder"),
      pendingNote: t("teamDrawer.pendingNote"),
      role: t("teamDrawer.role"),
      roleHint: t("teamDrawer.roleHint"),
      saveCreate: t("teamDrawer.saveCreate"),
      save: t("teamDrawer.save"),
      title: t("teamDrawer.title"),
    },
    teamPage: {
      description: t("teamPage.description"),
      resyncMembers: t("teamPage.resyncMembers"),
      resyncing: t("teamPage.resyncing"),
      title: t("teamPage.title"),
    },
    teamIntegration: {
      clientId: t("teamIntegration.clientId"),
      clientSecret: t("teamIntegration.clientSecret"),
      description: t("teamIntegration.description"),
      edit: t("teamIntegration.edit"),
      editDescription: t("teamIntegration.editDescription"),
      editTitle: t("teamIntegration.editTitle"),
      hideSecret: t("teamIntegration.hideSecret"),
      keepCurrentSecret: t("teamIntegration.keepCurrentSecret"),
      notConfigured: t("teamIntegration.notConfigured"),
      resyncMembers: t("teamIntegration.resyncMembers"),
      save: t("teamIntegration.save"),
      saving: t("teamIntegration.saving"),
      secretHint: t("teamIntegration.secretHint"),
      secretReplaceLabel: t("teamIntegration.secretReplaceLabel"),
      showSecret: t("teamIntegration.showSecret"),
      storedSecurely: t("teamIntegration.storedSecurely"),
      tenantId: t("teamIntegration.tenantId"),
      title: t("teamIntegration.title"),
    },
    errors: {
      loadSettings: t("errors.loadSettings"),
      loadTeam: t("errors.loadTeam"),
      resyncTeam: t("errors.resyncTeam"),
      saveCompany: t("errors.saveCompany"),
      saveMember: t("errors.saveMember"),
    },
  };
}
