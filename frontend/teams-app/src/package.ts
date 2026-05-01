import { spawnSync } from "node:child_process";
import {
  copyFileSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import {
  buildTeamsAppManifest,
  buildTeamsAppLocalizationFiles,
  buildTeamsPersonalTabConfig,
  DEFAULT_TEAMS_APP_COLOR_ICON_FILE,
  DEFAULT_TEAMS_APP_OUTLINE_ICON_FILE,
  type TeamsPersonalTabEnvInput,
} from "./index";
import {
  DEFAULT_TEAMS_APP_ENV_NAME,
  loadTeamsAppEnv,
  normalizeTeamsAppEnvName,
  type TeamsAppProcessEnv,
} from "./env";

export interface CreateTeamsAppPackageInput {
  envName?: string;
  outputPath?: string;
  packageRoot?: string;
  processEnv?: TeamsAppProcessEnv;
}

export interface CreatedTeamsAppPackage {
  envName: string;
  manifestPath: string;
  packageZipPath: string;
  stagingDirPath: string;
}

const DEFAULT_TEAMS_APP_PACKAGE_DIR = "package";
const DEFAULT_TEAMS_APP_ASSETS_DIR = "assets";
const defaultPackageRoot = fileURLToPath(new URL("../", import.meta.url));

export function createTeamsAppPackage(
  input: CreateTeamsAppPackageInput = {},
): CreatedTeamsAppPackage {
  const envName = normalizeTeamsAppEnvName(input.envName ?? DEFAULT_TEAMS_APP_ENV_NAME);
  const packageRoot = resolve(input.packageRoot ?? defaultPackageRoot);
  const outputPath = resolve(
    input.outputPath ?? buildDefaultTeamsAppPackageOutputPath(packageRoot, envName),
  );
  const env = loadTeamsAppEnv({
    envName,
    packageRoot,
    processEnv: input.processEnv,
  }) as TeamsPersonalTabEnvInput & { npm_package_version?: string };
  const manifest = buildTeamsAppManifest(
    buildTeamsPersonalTabConfig(env),
    env.npm_package_version ?? "0.1.0",
  );
  const localizationFiles = buildTeamsAppLocalizationFiles(manifest);
  const stagingDirPath = mkdtempSync(join(tmpdir(), `keeya-teams-app-package-${envName}-`));
  const manifestPath = join(stagingDirPath, "manifest.json");
  const colorIconPath = resolveTeamsAppAssetPath(packageRoot, DEFAULT_TEAMS_APP_COLOR_ICON_FILE);
  const outlineIconPath = resolveTeamsAppAssetPath(
    packageRoot,
    DEFAULT_TEAMS_APP_OUTLINE_ICON_FILE,
  );

  mkdirSync(dirname(outputPath), { recursive: true });
  rmSync(outputPath, { force: true });

  // 中文注释：Teams 上传包必须是一个扁平 zip，里面直接放 `manifest.json` 和两张图标。
  // 因此这里先在临时 staging 目录生成“最终上传时长什么样”的扁平文件集，
  // 再统一交给 `zip` 压缩，避免把源码目录层级或临时文件误打进安装包。
  writeFileSync(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
  // 中文注释：manifest 的 `localizationInfo.additionalLanguages[].file` 指向的是
  // zip 根目录里的实际 JSON 文件。这里从最终 manifest 生成语言文件并和 manifest
  // 放在同一个 staging 根目录，避免 Teams 上传时出现 manifest 引用存在但包内缺文件。
  for (const [fileName, localizationFile] of Object.entries(localizationFiles)) {
    writeFileSync(
      join(stagingDirPath, fileName),
      `${JSON.stringify(localizationFile, null, 2)}\n`,
      "utf8",
    );
  }
  copyFileSync(colorIconPath, join(stagingDirPath, DEFAULT_TEAMS_APP_COLOR_ICON_FILE));
  copyFileSync(outlineIconPath, join(stagingDirPath, DEFAULT_TEAMS_APP_OUTLINE_ICON_FILE));

  const zipResult = spawnSync(
    "zip",
    [
      "-q",
      outputPath,
      "manifest.json",
      ...Object.keys(localizationFiles),
      DEFAULT_TEAMS_APP_COLOR_ICON_FILE,
      DEFAULT_TEAMS_APP_OUTLINE_ICON_FILE,
    ],
    {
      cwd: stagingDirPath,
      encoding: "utf8",
    },
  );

  if (zipResult.status !== 0) {
    throw new Error(
      [
        "Teams app package zip creation failed.",
        zipResult.stderr?.trim(),
        zipResult.stdout?.trim(),
      ]
        .filter(Boolean)
        .join("\n"),
    );
  }

  return {
    envName,
    manifestPath,
    packageZipPath: outputPath,
    stagingDirPath,
  };
}

export function buildDefaultTeamsAppPackageOutputPath(packageRoot: string, envName: string) {
  return join(packageRoot, DEFAULT_TEAMS_APP_PACKAGE_DIR, `keeya-teams-app.${envName}.zip`);
}

function resolveTeamsAppAssetPath(packageRoot: string, filename: string) {
  const assetPath = join(packageRoot, DEFAULT_TEAMS_APP_ASSETS_DIR, filename);

  if (!existsSync(assetPath)) {
    throw new Error(`Teams app asset is missing: ${assetPath}`);
  }

  return assetPath;
}
