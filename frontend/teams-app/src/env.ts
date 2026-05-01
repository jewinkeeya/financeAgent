import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

export const DEFAULT_TEAMS_APP_ENV_NAME = "local";

export type TeamsAppProcessEnv = Record<string, string | undefined>;

export interface LoadTeamsAppEnvInput {
  envName?: string;
  packageRoot: string;
  processEnv?: TeamsAppProcessEnv;
}

// 中文注释：Teams manifest 生成脚本本质上只是一个 Node CLI，默认不会像 Vite 那样
// 自动帮我们加载 `.env*`。这里显式实现一个最小 env loader，只认当前项目约定的
// `env/.env.local|dev|prod` 三份真相源，再由命令行进程环境做最终覆盖。
// 这样可以避免 Teams Toolkit 残留配置和我们自己的 manifest 配置混在一起。
export function loadTeamsAppEnv(input: LoadTeamsAppEnvInput): TeamsAppProcessEnv {
  const mergedEnv: TeamsAppProcessEnv = {};
  const envName = normalizeTeamsAppEnvName(input.envName);

  for (const filename of buildTeamsAppEnvFilenames(envName)) {
    const filePath = join(input.packageRoot, filename);

    if (!existsSync(filePath)) {
      continue;
    }

    Object.assign(mergedEnv, parseTeamsAppEnvFile(readFileSync(filePath, "utf8")));
  }

  return {
    ...mergedEnv,
    ...(input.processEnv ?? process.env),
  };
}

// 中文注释：当前 teams-app 只需要解析简单的 `KEY=value` 形式；为了兼容团队里已经
// 习惯的 shell 写法，这里额外接受 `export KEY=value`。我们不在这里引入更重的依赖，
// 只覆盖 manifest 所需的基础语法，避免为了一个小 CLI 增加额外维护面。
export function parseTeamsAppEnvFile(source: string): TeamsAppProcessEnv {
  const parsedEnv: TeamsAppProcessEnv = {};

  for (const rawLine of source.split(/\r?\n/u)) {
    const line = rawLine.trim();

    if (!line || line.startsWith("#")) {
      continue;
    }

    const normalizedLine = line.startsWith("export ") ? line.slice("export ".length) : line;
    const separatorIndex = normalizedLine.indexOf("=");

    if (separatorIndex <= 0) {
      continue;
    }

    const key = normalizedLine.slice(0, separatorIndex).trim();
    const rawValue = normalizedLine.slice(separatorIndex + 1).trim();

    if (!key) {
      continue;
    }

    parsedEnv[key] = stripWrappedQuotes(rawValue);
  }

  return parsedEnv;
}

// 中文注释：当前仓库里的 Teams 环境名同时存在 Toolkit 的 `dev/prod` 口径和前端常见的
// `development/production` 口径，这里统一折叠成同一组文件名，避免脚本或文档里写法
// 不一致时加载到错误环境。
export function normalizeTeamsAppEnvName(rawValue?: string) {
  const normalizedValue = rawValue?.trim().toLowerCase();

  switch (normalizedValue) {
    case undefined:
    case "":
    case "local":
      return "local";
    case "dev":
    case "development":
      return "dev";
    case "prod":
    case "production":
      return "prod";
    default:
      return normalizedValue;
  }
}

export function buildTeamsAppEnvFilenames(envName: string) {
  return [`env/.env.${envName}`];
}

function stripWrappedQuotes(value: string) {
  if (
    (value.startsWith('"') && value.endsWith('"')) ||
    (value.startsWith("'") && value.endsWith("'"))
  ) {
    return value.slice(1, -1);
  }

  return value;
}
