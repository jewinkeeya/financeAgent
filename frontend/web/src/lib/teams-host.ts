export const TEAMS_HOST_QUERY_FLAG = "teams_host";
export const TEAMS_THEME_QUERY_PARAM = "teams_theme";
export const TEAMS_LOCALE_QUERY_PARAM = "teams_locale";
export const TEAMS_ENTITY_ID_QUERY_PARAM = "teams_entity_id";
export const TEAMS_LOGIN_HINT_QUERY_PARAM = "teams_login_hint";

export type TeamsHostTheme = "contrast" | "dark" | "default";

export type TeamsHostBootstrap = {
  entityId: string | null;
  isTeamsHostHint: boolean;
  locale: string | null;
  loginHint: string | null;
  theme: TeamsHostTheme;
};

export type TeamsHostContext = TeamsHostBootstrap & {
  frameContext: string | null;
  hostClientType: string | null;
  status: "bootstrap_only" | "browser" | "sdk_ready" | "sdk_unavailable";
};

type TeamsSdkContextLike = {
  app?: {
    host?: {
      clientType?: string | null;
      name?: string | null;
    } | null;
    locale?: string | null;
    theme?: string | null;
  } | null;
  page?: {
    id?: string | null;
    frameContext?: string | null;
  } | null;
  user?: {
    loginHint?: string | null;
  } | null;
};

type TeamsClientLibrary = {
  app: {
    getContext: () => Promise<TeamsSdkContextLike>;
    initialize: () => Promise<void> | void;
    registerOnThemeChangeHandler: (handler: (theme: string) => void) => void;
  };
  authentication: {
    getAuthToken: (options: { silent: boolean }) => Promise<string>;
  };
};
let teamsClientPromise: Promise<TeamsClientLibrary> | null = null;

export function readTeamsHostBootstrap(searchParams: URLSearchParams): TeamsHostBootstrap {
  // 中文注释：Teams manifest 里的 URL 占位符只提供一个“启动快照”，
  // 不能替代运行时 SDK。这里先把 query 里的宿主线索解析出来，供登录页预填邮箱、
  // 初始主题落地和直接深链刷新时兜底使用，后续再由 SDK 补全更可信的上下文。
  return {
    entityId: readNullableSearchParam(searchParams, TEAMS_ENTITY_ID_QUERY_PARAM),
    isTeamsHostHint: searchParams.get(TEAMS_HOST_QUERY_FLAG) === "1",
    locale: readNullableSearchParam(searchParams, TEAMS_LOCALE_QUERY_PARAM),
    loginHint: readNullableSearchParam(searchParams, TEAMS_LOGIN_HINT_QUERY_PARAM),
    theme: normalizeTeamsTheme(searchParams.get(TEAMS_THEME_QUERY_PARAM)),
  };
}

export function createBrowserTeamsHostContext(
  bootstrap: TeamsHostBootstrap,
): TeamsHostContext {
  return {
    ...bootstrap,
    frameContext: null,
    hostClientType: null,
    status: bootstrap.isTeamsHostHint ? "bootstrap_only" : "browser",
  };
}

export function mergeTeamsHostContext(
  bootstrap: TeamsHostBootstrap,
  sdkContext: TeamsSdkContextLike,
): TeamsHostContext {
  return {
    entityId: sdkContext.page?.id ?? bootstrap.entityId,
    frameContext: sdkContext.page?.frameContext ?? null,
    hostClientType:
      sdkContext.app?.host?.clientType ?? sdkContext.app?.host?.name ?? null,
    isTeamsHostHint: true,
    locale: sdkContext.app?.locale ?? bootstrap.locale,
    loginHint: sdkContext.user?.loginHint ?? bootstrap.loginHint,
    status: "sdk_ready",
    theme: normalizeTeamsTheme(sdkContext.app?.theme ?? bootstrap.theme),
  };
}

export function applyTeamsThemeToDocument(
  theme: TeamsHostTheme,
  documentRef: Document,
) {
  // 中文注释：Teams Tab 允许宿主在运行时切换浅色/深色/高对比主题；
  // 我们把归一化后的 theme 写到 `documentElement.dataset`，让全局 CSS token
  // 可以在不侵入业务页面组件的前提下整体切换外观。
  documentRef.documentElement.dataset.teamsTheme = theme;
}

export async function connectTeamsHost(
  bootstrap: TeamsHostBootstrap,
  handlers: {
    onContext: (context: TeamsHostContext) => void;
    onUnavailable: () => void;
  },
) {
  try {
    const teamsClient = await loadTeamsClientLibrary();
    await teamsClient.app.initialize();
    const sdkContext = await teamsClient.app.getContext();

    handlers.onContext(mergeTeamsHostContext(bootstrap, sdkContext));
    registerThemeChangeHandler(teamsClient, handlers.onContext, bootstrap, sdkContext);
  } catch {
    handlers.onUnavailable();
  }
}

async function loadTeamsClientLibrary(): Promise<TeamsClientLibrary> {
  // 中文注释：Teams SSO 取 token 前必须加载真实 Teams SDK；`frontend/web`
  // 已经显式声明 `@microsoft/teams-js` 依赖，所以这里必须让 Vite 在构建/开发
  // 阶段解析并打包该模块。不能使用 Vite ignore directive 或变量 specifier，否则浏览器会
  // 原样执行裸模块动态导入，在 Teams 里报 “Failed to resolve module specifier”。
  return import("@microsoft/teams-js") as Promise<TeamsClientLibrary>;
}

function registerThemeChangeHandler(
  teamsClient: TeamsClientLibrary,
  onContext: (context: TeamsHostContext) => void,
  bootstrap: TeamsHostBootstrap,
  sdkContext: TeamsSdkContextLike,
) {
  // 中文注释：TeamsJS 当前只提供注册式主题变化回调，没有对应的显式注销 API。
  // `TeamsShell` 作为 `/teams/*` 路由的稳定宿主布局，在一次挂载周期里只注册一次，
  // 因此这里直接复用同一份基础上下文并在主题变化时重新回写，不额外做重复订阅。
  teamsClient.app.registerOnThemeChangeHandler((nextTheme) => {
    onContext(
      mergeTeamsHostContext(bootstrap, {
        ...sdkContext,
        app: {
          ...sdkContext.app,
          theme: nextTheme,
        },
      }),
    );
  });
}

export function normalizeTeamsTheme(value: string | null | undefined): TeamsHostTheme {
  if (value === "dark" || value === "contrast") {
    return value;
  }

  return "default";
}

export function isTeamsPersonalTabHostWindow(windowRef: Window) {
  // 中文注释：Teams SSO token 获取必须是 `/teams/*` 的第一跳；`teams_host=1`
  // 只是 manifest 占位符注入的启动上下文，不能作为是否调用 SDK 的硬门禁。
  // 否则 Teams 客户端缓存旧 URL、重定向丢 query、或占位符未注入时，我们会在
  // 还没调用 `authentication.getAuthToken()` 之前就把用户打到 auth-unavailable。
  // 浏览器直接打开 `/teams/*` 时 SDK 初始化会失败并走 Teams 内部失败页，仍不会回落到 Web 登录。
  return windowRef.location.pathname.startsWith("/teams");
}

export async function requestTeamsTabSsoToken() {
  const teamsClient = await loadTeamsClient();
  try {
    return await teamsClient.authentication.getAuthToken({
      silent: true,
    });
  } catch {
    // 中文注释：首次安装或组织管理员尚未代表租户完成 consent 时，
    // Teams 往往无法在静默模式下直接签发 Personal Tab SSO token。
    // 这里先走 silent，失败后再显式允许宿主弹出交互式授权框，避免把
    // “本来只差一次 consent 的内部成员”错误地兜回 `/login`。
    return teamsClient.authentication.getAuthToken({
      silent: false,
    });
  }
}

async function loadTeamsClient() {
  if (!teamsClientPromise) {
    teamsClientPromise = (async () => {
      // 中文注释：`app.initialize()` 在 Teams 页面里可能被多个调用方复用
      // （主题桥接、自动登录等）。这里用模块级 Promise 合并初始化，避免同一轮
      // 页面挂载里重复触发 SDK 握手；SDK 解析统一经过 `loadTeamsClientLibrary()`，
      // 保证 Vite dev server 和生产构建都能把 Teams SDK 纳入同一份模块图。
      const teamsClient = await loadTeamsClientLibrary();
      await teamsClient.app.initialize();
      return teamsClient;
    })().catch((error) => {
      teamsClientPromise = null;
      throw error;
    });
  }

  return teamsClientPromise;
}

function readNullableSearchParam(searchParams: URLSearchParams, key: string) {
  const value = searchParams.get(key)?.trim();
  return value ? value : null;
}
