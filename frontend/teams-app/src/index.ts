export const TEAMS_HOST_QUERY_FLAG = "teams_host";
export const TEAMS_THEME_QUERY_PARAM = "teams_theme";
export const TEAMS_LOCALE_QUERY_PARAM = "teams_locale";
export const TEAMS_ENTITY_ID_QUERY_PARAM = "teams_entity_id";
export const TEAMS_LOGIN_HINT_QUERY_PARAM = "teams_login_hint";

export type TeamsStaticTabConfig = {
  contentUrl?: string;
  entityId: string;
  name?: string;
  scopes: ["personal"];
  websiteUrl?: string;
};

// 中文注释：Teams manifest 的语言声明和语言文件是上传包级别的 contract。
// 这里保持类型足够窄，只覆盖当前项目需要的默认英文 + 法语文件，避免把未验证的
// locale 运行时、Web 端 i18n 或 Teams schema 全量字段混进宿主壳。
export type TeamsAppLocalizationInfo = {
  additionalLanguages: Array<{
    file: string;
    languageTag: string;
  }>;
  defaultLanguageTag: string;
};

export type TeamsAppLocalizationFile = {
  $schema: string;
  [localizationKey: string]: string;
};

export type TeamsBotConfig = {
  botId: string;
  isNotificationOnly: false;
  scopes: ["personal"];
  supportsCalling: false;
  supportsFiles: true;
  supportsVideo: false;
};

export type TeamsPersonalAppConfig = {
  accentColor: string;
  appId: string;
  appName: string;
  bot?: TeamsBotConfig;
  descriptionFull: string;
  descriptionShort: string;
  developerName: string;
  manifestVersion: string;
  privacyUrl: string;
  staticTabs: TeamsStaticTabConfig[];
  termsOfUseUrl: string;
  validDomains: string[];
  webApplicationInfo?: TeamsWebApplicationInfo;
  websiteUrl: string;
};

// 中文注释：为了兼容前一轮已经接好的 CLI 和测试入口，这里保留旧导出名，
// 但真实语义已经升级成 “Teams Personal App 配置”，不再是单一 My Tasks tab。
export type TeamsPersonalTabConfig = TeamsPersonalAppConfig;

export type TeamsPersonalAppEnvInput = {
  KEEYA_TEAMS_ACCENT_COLOR?: string;
  KEEYA_TEAMS_APP_ID?: string;
  KEEYA_TEAMS_APP_NAME?: string;
  KEEYA_TEAMS_BASE_URL?: string;
  KEEYA_TEAMS_BOT_ID?: string;
  KEEYA_TEAMS_DEVELOPER_NAME?: string;
  KEEYA_TEAMS_DESCRIPTION_FULL?: string;
  KEEYA_TEAMS_DESCRIPTION_SHORT?: string;
  KEEYA_TEAMS_MANIFEST_VERSION?: string;
  KEEYA_TEAMS_APPROVALS_PATH?: string;
  KEEYA_TEAMS_PRIVACY_PATH?: string;
  KEEYA_TEAMS_SETTINGS_PATH?: string;
  KEEYA_TEAMS_SSO_APP_ID?: string;
  // 中文注释：保留这个字段是为了兼容旧 `.env` 文件和脚本调用方；manifest 生成
  // 不再把它当真相源，而是从 `KEEYA_TEAMS_BASE_URL + KEEYA_TEAMS_SSO_APP_ID`
  // 派生 resource，避免 dev tunnel 换域名后旧 resource 漂移。
  KEEYA_TEAMS_SSO_RESOURCE?: string;
  KEEYA_TEAMS_TASKS_PATH?: string;
  KEEYA_TEAMS_TERMS_PATH?: string;
  KEEYA_TEAMS_VALID_DOMAINS?: string;
  KEEYA_TEAMS_WEBSITE_PATH?: string;
};

export type TeamsPersonalTabEnvInput = TeamsPersonalAppEnvInput;

export type TeamsAppManifestIcons = {
  color: string;
  outline: string;
};

export type TeamsWebApplicationInfo = {
  id: string;
  resource: string;
};

export type TeamsAppManifest = {
  $schema: string;
  accentColor: string;
  bots?: TeamsBotConfig[];
  description: {
    full: string;
    short: string;
  };
  developer: {
    name: string;
    privacyUrl: string;
    termsOfUseUrl: string;
    websiteUrl: string;
  };
  id: string;
  icons: TeamsAppManifestIcons;
  localizationInfo: TeamsAppLocalizationInfo;
  manifestVersion: string;
  name: {
    full: string;
    short: string;
  };
  permissions?: ["identity"];
  staticTabs: TeamsStaticTabConfig[];
  validDomains: string[];
  version: string;
  webApplicationInfo?: TeamsWebApplicationInfo;
};

const DEFAULT_MANIFEST_VERSION = "1.17";
const DEFAULT_APPROVALS_PATH = "/teams/approvals";
const DEFAULT_TASKS_PATH = "/teams/tasks";
const DEFAULT_SETTINGS_PATH = "/teams/settings";
const DEFAULT_WEBSITE_PATH = "/teams/approvals";
const DEFAULT_PRIVACY_PATH = "/privacy";
const DEFAULT_TERMS_PATH = "/terms";
const DEFAULT_ACCENT_COLOR = "#1D7F64";
const DEFAULT_APP_NAME = "Keeya Finance";
const DEFAULT_DESCRIPTION_SHORT = "Keeya finance task workspace.";
const DEFAULT_DESCRIPTION_FULL =
  "Keeya Finance Teams personal app with bot chat, approvals, tasks, and settings tabs.";
const DEFAULT_DEVELOPER_NAME = "Keeya";
const DEFAULT_APPROVALS_ENTITY_ID = "keeya-approvals";
const DEFAULT_TASKS_ENTITY_ID = "keeya-tasks";
const DEFAULT_SETTINGS_ENTITY_ID = "keeya-settings";
const RESERVED_CONVERSATIONS_ENTITY_ID = "conversations";
export const DEFAULT_TEAMS_APP_COLOR_ICON_FILE = "color.png";
export const DEFAULT_TEAMS_APP_OUTLINE_ICON_FILE = "outline.png";
const MANIFEST_SCHEMA_URL =
  "https://developer.microsoft.com/json-schemas/teams/v1.17/MicrosoftTeams.schema.json";
// 中文注释：Teams localization schema 版本必须跟 manifestVersion 保持同一条
// schema 线；语言文件本身不参与业务计算，只覆盖 Teams 外壳里可见的 app 描述
// 和 static tab 标签。
const LOCALIZATION_SCHEMA_BASE_URL = "https://developer.microsoft.com/json-schemas/teams";
const DEFAULT_TEAMS_APP_LANGUAGE_TAG = "en";
const FRENCH_TEAMS_APP_LANGUAGE_TAG = "fr";
const FRENCH_TEAMS_APP_LOCALIZATION_FILE = "fr.json";
const FRENCH_APP_NAME_SHORT = "Keeya Finance";
const FRENCH_APP_NAME_FULL = "Keeya Finance";
const FRENCH_DESCRIPTION_SHORT = "Espace de travail des tâches financières Keeya.";
const FRENCH_DESCRIPTION_FULL =
  "Application personnelle Keeya Finance pour Teams avec chat bot, approbations, tâches et paramètres.";
const FRENCH_TAB_NAMES_BY_ENTITY_ID: Record<string, string> = {
  [DEFAULT_APPROVALS_ENTITY_ID]: "Approbations",
  [DEFAULT_TASKS_ENTITY_ID]: "Tâches",
  [DEFAULT_SETTINGS_ENTITY_ID]: "Paramètres",
};

export function buildTeamsTabBootstrapQuery() {
  // 中文注释：Personal Tab 的 manifest 只能在 URL 里放静态字符串或占位符。
  // 这里统一把 Teams host 需要的最小启动信息编码进 query，保证首次进入
  // `/teams/approvals`、`/teams/tasks`、`/teams/settings` 时，即便 SDK 还没初始化完成，Web 端也能
  // 先知道“这是 Teams 宿主、当前主题/语言是什么、登录邮箱提示是什么”。
  const params = new URLSearchParams({
    [TEAMS_HOST_QUERY_FLAG]: "1",
    [TEAMS_THEME_QUERY_PARAM]: "{app.theme}",
    [TEAMS_LOCALE_QUERY_PARAM]: "{app.locale}",
    [TEAMS_ENTITY_ID_QUERY_PARAM]: "{page.id}",
    [TEAMS_LOGIN_HINT_QUERY_PARAM]: "{user.loginHint}",
  });

  return params.toString();
}

export function buildTeamsPersonalAppConfig(
  env: TeamsPersonalAppEnvInput,
): TeamsPersonalAppConfig {
  const appId = readRequiredEnv(env, "KEEYA_TEAMS_APP_ID");
  const baseUrl = readRequiredEnv(env, "KEEYA_TEAMS_BASE_URL");
  // 中文注释：Approvals 现在是 Teams Personal App 的正式 hosted tab。
  // 路径仍保留 env 覆盖能力，这样本地预览、dev tunnel 或后续路径迁移时，
  // manifest 生成脚本无需修改源码就能保持 tab URL 与 Web 路由一致。
  const approvalsPath = readOptionalEnv(
    env,
    "KEEYA_TEAMS_APPROVALS_PATH",
    DEFAULT_APPROVALS_PATH,
  );
  const tasksPath = readOptionalEnv(
    env,
    "KEEYA_TEAMS_TASKS_PATH",
    DEFAULT_TASKS_PATH,
  );
  const settingsPath = readOptionalEnv(
    env,
    "KEEYA_TEAMS_SETTINGS_PATH",
    DEFAULT_SETTINGS_PATH,
  );
  const websitePath = readOptionalEnv(env, "KEEYA_TEAMS_WEBSITE_PATH", DEFAULT_WEBSITE_PATH);
  const privacyPath = readOptionalEnv(env, "KEEYA_TEAMS_PRIVACY_PATH", DEFAULT_PRIVACY_PATH);
  const termsPath = readOptionalEnv(env, "KEEYA_TEAMS_TERMS_PATH", DEFAULT_TERMS_PATH);
  const botId = readOptionalEnv(env, "KEEYA_TEAMS_BOT_ID");
  const additionalDomains = splitCsv(readOptionalEnv(env, "KEEYA_TEAMS_VALID_DOMAINS"));

  return {
    accentColor: readOptionalEnv(env, "KEEYA_TEAMS_ACCENT_COLOR", DEFAULT_ACCENT_COLOR),
    appId,
    appName: readOptionalEnv(env, "KEEYA_TEAMS_APP_NAME", DEFAULT_APP_NAME),
    bot: botId
      ? {
          botId,
          isNotificationOnly: false,
          scopes: ["personal"],
          supportsFiles: true,
          supportsCalling: false,
          supportsVideo: false,
        }
      : undefined,
    descriptionFull: readOptionalEnv(
      env,
      "KEEYA_TEAMS_DESCRIPTION_FULL",
      DEFAULT_DESCRIPTION_FULL,
    ),
    descriptionShort: readOptionalEnv(
      env,
      "KEEYA_TEAMS_DESCRIPTION_SHORT",
      DEFAULT_DESCRIPTION_SHORT,
    ),
    developerName: readOptionalEnv(
      env,
      "KEEYA_TEAMS_DEVELOPER_NAME",
      DEFAULT_DEVELOPER_NAME,
    ),
    manifestVersion: readOptionalEnv(
      env,
      "KEEYA_TEAMS_MANIFEST_VERSION",
      DEFAULT_MANIFEST_VERSION,
    ),
    privacyUrl: buildAbsoluteUrl(baseUrl, privacyPath),
    staticTabs: buildPersonalAppTabs(baseUrl, approvalsPath, tasksPath, settingsPath, Boolean(botId)),
    termsOfUseUrl: buildAbsoluteUrl(baseUrl, termsPath),
    validDomains: extractValidDomains([baseUrl, ...additionalDomains]),
    webApplicationInfo: buildTeamsWebApplicationInfo(env, baseUrl, botId),
    websiteUrl: buildAbsoluteUrl(baseUrl, websitePath),
  };
}

export function buildTeamsPersonalTabConfig(
  env: TeamsPersonalTabEnvInput,
): TeamsPersonalTabConfig {
  return buildTeamsPersonalAppConfig(env);
}

export function buildTeamsAppManifest(
  config: TeamsPersonalAppConfig,
  version = "0.1.0",
): TeamsAppManifest {
  // 中文注释：manifest 生成只负责把已经校验过的宿主配置映射成 Teams
  // schema 所需字段，不在这里猜测真实 app id、bot id 或环境域名，避免再次回到
  // “源码里写死 localhost / 全零 app id” 的状态。
  return {
    $schema: MANIFEST_SCHEMA_URL,
    accentColor: config.accentColor,
    bots: config.bot ? [config.bot] : undefined,
    description: {
      full: config.descriptionFull,
      short: config.descriptionShort,
    },
    developer: {
      name: config.developerName,
      privacyUrl: config.privacyUrl,
      termsOfUseUrl: config.termsOfUseUrl,
      websiteUrl: config.websiteUrl,
    },
    id: config.appId,
    // 中文注释：Teams 自定义应用上传时要求 manifest 明确声明两张包内图标文件。
    // 这里把文件名固定成仓库内的稳定资源约定，避免 CLI 在不同环境各自猜文件名，
    // 导致 manifest 写的是一套、zip 真正带的是另一套，最终 sideload 失败。
    icons: {
      color: DEFAULT_TEAMS_APP_COLOR_ICON_FILE,
      outline: DEFAULT_TEAMS_APP_OUTLINE_ICON_FILE,
    },
    localizationInfo: buildTeamsAppLocalizationInfo(),
    manifestVersion: config.manifestVersion,
    name: {
      full: config.appName,
      short: shortenAppName(config.appName),
    },
    permissions: config.webApplicationInfo ? ["identity"] : undefined,
    staticTabs: config.staticTabs,
    validDomains: config.validDomains,
    version,
    webApplicationInfo: config.webApplicationInfo,
  };
}

export function buildTeamsAppLocalizationFiles(
  manifest: TeamsAppManifest,
): Record<string, TeamsAppLocalizationFile> {
  const frenchLocalization: TeamsAppLocalizationFile = {
    $schema: buildTeamsLocalizationSchemaUrl(manifest.manifestVersion),
    // 中文注释：Teams localization schema 要求附加语言文件也提供 app name。
    // 即使当前品牌名在英法下保持不变，也必须显式写入 `name.short/full`，
    // 否则 Teams 上传包会在 schema validation 阶段直接拒绝。
    "name.short": FRENCH_APP_NAME_SHORT,
    "name.full": FRENCH_APP_NAME_FULL,
    "description.short": FRENCH_DESCRIPTION_SHORT,
    "description.full": FRENCH_DESCRIPTION_FULL,
  };

  // 中文注释：Teams localization 文件用 `staticTabs[n].name` 这种下标路径表达翻译，
  // 而当前 manifest 会根据是否配置 Bot 动态插入 `conversations` tab。这里必须从
  // 最终 manifest 反推下标，只给真正带 `name` 的 hosted tab 写法语标签，避免
  // Bot chat tab 存在或缺席时把 Approvals/Tasks/Settings 的翻译错位。
  manifest.staticTabs.forEach((tab, index) => {
    const localizedName = FRENCH_TAB_NAMES_BY_ENTITY_ID[tab.entityId];

    if (tab.name && localizedName) {
      frenchLocalization[`staticTabs[${index}].name`] = localizedName;
    }
  });

  return {
    [FRENCH_TEAMS_APP_LOCALIZATION_FILE]: frenchLocalization,
  };
}

function buildTeamsAppLocalizationInfo(): TeamsAppLocalizationInfo {
  // 中文注释：主 manifest 继续承载英文默认文案，`localizationInfo` 只声明 Teams
  // 客户端可额外加载的语言文件。这样英语包不需要重复生成 `en.json`，而法语用户
  // 会从同一个上传 zip 根目录读取 `fr.json` 覆盖 tab 名称和描述。
  return {
    defaultLanguageTag: DEFAULT_TEAMS_APP_LANGUAGE_TAG,
    additionalLanguages: [
      {
        languageTag: FRENCH_TEAMS_APP_LANGUAGE_TAG,
        file: FRENCH_TEAMS_APP_LOCALIZATION_FILE,
      },
    ],
  };
}

function buildTeamsLocalizationSchemaUrl(manifestVersion: string) {
  return `${LOCALIZATION_SCHEMA_BASE_URL}/v${manifestVersion}/MicrosoftTeams.Localization.schema.json`;
}

function buildTeamsWebApplicationInfo(
  env: TeamsPersonalAppEnvInput,
  baseUrl: string,
  botId: string | undefined,
) {
  const ssoAppId = readOptionalEnv(env, "KEEYA_TEAMS_SSO_APP_ID");

  if (!ssoAppId) {
    return undefined;
  }
  // 中文注释：Teams Personal Tab 的自动登录依赖 manifest 里的
  // `webApplicationInfo`。resource 含有 tab host 域名，因此它必须从当前
  // `KEEYA_TEAMS_BASE_URL` 派生，而不能继续依赖容易随 tunnel 轮换而过期的手写 env。
  // 当同一个 Teams app 同时声明 Bot 能力时，Microsoft 要求 Application ID URI
  // 使用 `botid-<bot app id>` 后缀；否则 Teams SSO 会向 Entra 请求不存在的 resource。
  return {
    id: ssoAppId,
    resource: buildTeamsSsoResource(baseUrl, botId ? `botid-${botId}` : ssoAppId),
  } satisfies TeamsWebApplicationInfo;
}

function buildPersonalAppTabs(
  baseUrl: string,
  approvalsPath: string,
  tasksPath: string,
  settingsPath: string,
  includeBotChat: boolean,
) {
  const tabs: TeamsStaticTabConfig[] = [];

  // 中文注释：当 manifest 声明了 personal-scope bot 时，Teams 会默认把 bot chat
  // 作为个人应用的首个导航项。这里显式加入保留 entityId `conversations`，
  // 用来把 “Chat=Bot” 固定进和 dashboard/settings 同一组导航定义中。
  if (includeBotChat) {
    tabs.push({
      entityId: RESERVED_CONVERSATIONS_ENTITY_ID,
      scopes: ["personal"],
    });
  }

  // 中文注释：Personal App 的 hosted tabs 顺序要和产品导航一致：
  // 先给出新的 Approvals 入口，再是 My Tasks 和 Settings。
  // 这样用户打开 Teams 个人应用时，审批入口的视觉位置和 manifest 定义保持稳定。
  tabs.push(
    buildHostedStaticTab({
      baseUrl,
      entityId: DEFAULT_APPROVALS_ENTITY_ID,
      name: "Approvals",
      path: approvalsPath,
    }),
  );
  tabs.push(
    buildHostedStaticTab({
      baseUrl,
      entityId: DEFAULT_TASKS_ENTITY_ID,
      name: "Tasks",
      path: tasksPath,
    }),
  );
  tabs.push(
    buildHostedStaticTab({
      baseUrl,
      entityId: DEFAULT_SETTINGS_ENTITY_ID,
      name: "Settings",
      path: settingsPath,
    }),
  );

  return tabs;
}

function buildHostedStaticTab(input: {
  baseUrl: string;
  entityId: string;
  name: string;
  path: string;
}): TeamsStaticTabConfig {
  return {
    contentUrl: buildContentUrl(input.baseUrl, input.path),
    entityId: input.entityId,
    name: input.name,
    scopes: ["personal"],
    websiteUrl: buildAbsoluteUrl(input.baseUrl, input.path),
  };
}

function buildContentUrl(baseUrl: string, path: string) {
  const url = new URL(buildAbsoluteUrl(baseUrl, path));
  const bootstrapParams = new URLSearchParams(buildTeamsTabBootstrapQuery());

  bootstrapParams.forEach((value, key) => {
    if (!url.searchParams.has(key)) {
      url.searchParams.set(key, value);
    }
  });

  return url.toString();
}

function buildAbsoluteUrl(baseUrl: string, path: string) {
  return new URL(normalizeRelativePath(path), ensureTrailingSlash(baseUrl)).toString();
}

function buildTeamsSsoResource(baseUrl: string, resourceSuffix: string) {
  return `api://${new URL(ensureTrailingSlash(baseUrl)).host}/${resourceSuffix}`;
}

function shortenAppName(appName: string) {
  const trimmedName = appName.trim();
  return trimmedName.length <= 30 ? trimmedName : trimmedName.slice(0, 30).trimEnd();
}

function extractValidDomains(values: string[]) {
  const hostnames = new Set<string>();

  for (const value of values) {
    const trimmedValue = value.trim();
    if (!trimmedValue) {
      continue;
    }

    const normalizedValue = trimmedValue.includes("://")
      ? trimmedValue
      : `https://${trimmedValue}`;
    hostnames.add(new URL(normalizedValue).hostname);
  }

  return Array.from(hostnames);
}

function readRequiredEnv(
  env: TeamsPersonalAppEnvInput,
  key: keyof TeamsPersonalAppEnvInput,
) {
  const value = env[key]?.trim();
  if (!value) {
    throw new Error(`${key} is required to build the Teams manifest.`);
  }
  return value;
}

function readOptionalEnv(
  env: TeamsPersonalAppEnvInput,
  key: keyof TeamsPersonalAppEnvInput,
  fallback = "",
) {
  return env[key]?.trim() || fallback;
}

function splitCsv(value: string) {
  return value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

function ensureTrailingSlash(value: string) {
  return value.endsWith("/") ? value : `${value}/`;
}

function normalizeRelativePath(value: string) {
  return value.startsWith("/") ? value.slice(1) : value;
}
