import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import {
  buildTeamsAppManifest,
  buildTeamsAppLocalizationFiles,
  buildTeamsPersonalTabConfig,
  type TeamsPersonalTabEnvInput,
} from "../index";
import { DEFAULT_TEAMS_APP_ENV_NAME, loadTeamsAppEnv } from "../env";

const packageRoot = fileURLToPath(new URL("../../", import.meta.url));
const cliArgs = parseCliArgs(process.argv.slice(2));
const outputPath = resolve(packageRoot, cliArgs.outputPath ?? "package/manifest.generated.json");

// 中文注释：manifest 生成命令只读取进程环境并写出产物文件，不尝试自动猜测
// 当前部署域名或 Teams app id。这样本地、SIT、生产都能复用同一套脚本，
// 但每个环境都必须显式提供自己的配置，避免把错误环境的 manifest 打包出去。
// 这里额外补 `.env` / `.env.local` 读取，是为了让 teams-app 的配置体验和 web 包
// 更接近：团队默认值可以放 `.env`，个人机器覆盖放 `.env.local`，命令行 export 仍然
// 保留最高优先级。
const env = loadTeamsAppEnv({
  envName: cliArgs.envName,
  packageRoot,
  processEnv: process.env,
}) as TeamsPersonalTabEnvInput & { npm_package_version?: string };
const config = buildTeamsPersonalTabConfig(env);
const manifest = buildTeamsAppManifest(config, env.npm_package_version ?? "0.1.0");
const localizationFiles = buildTeamsAppLocalizationFiles(manifest);
const outputDir = dirname(outputPath);

mkdirSync(outputDir, { recursive: true });
writeFileSync(outputPath, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
// 中文注释：inspectable manifest 快照和真实打包路径共用同一个 localization
// 生成函数。这样开发者打开 `package/manifest.generated.json` 时，旁边总有与
// `localizationInfo` 引用一致的 `fr.json`，不会出现快照可读但 sideload 包不一致。
for (const [fileName, localizationFile] of Object.entries(localizationFiles)) {
  writeFileSync(
    resolve(outputDir, fileName),
    `${JSON.stringify(localizationFile, null, 2)}\n`,
    "utf8",
  );
}

process.stdout.write(
  `${[
    `Teams manifest generated at ${outputPath}`,
    ...Object.keys(localizationFiles).map((fileName) =>
      `Teams localization generated at ${resolve(outputDir, fileName)}`,
    ),
  ].join("\n")}\n`,
);

function parseCliArgs(argv: string[]) {
  let envName = process.env.KEEYA_TEAMS_ENV ?? DEFAULT_TEAMS_APP_ENV_NAME;
  let outputPath: string | undefined;

  for (let index = 0; index < argv.length; index += 1) {
    const currentArg = argv[index];

    if (currentArg === "--env") {
      envName = argv[index + 1] ?? envName;
      index += 1;
      continue;
    }

    if (!currentArg.startsWith("--") && !outputPath) {
      outputPath = currentArg;
    }
  }

  return {
    envName,
    outputPath,
  };
}
