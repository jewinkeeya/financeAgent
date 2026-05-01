import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

import {
  buildDefaultTeamsAppPackageOutputPath,
  createTeamsAppPackage,
} from "../package";
import { DEFAULT_TEAMS_APP_ENV_NAME, normalizeTeamsAppEnvName } from "../env";

const packageRoot = fileURLToPath(new URL("../../", import.meta.url));
const cliArgs = parseCliArgs(process.argv.slice(2));
const normalizedEnvName = normalizeTeamsAppEnvName(cliArgs.envName);
const outputPath = resolve(
  packageRoot,
  cliArgs.outputPath ?? buildDefaultTeamsAppPackageOutputPath(packageRoot, normalizedEnvName),
);
const packageResult = createTeamsAppPackage({
  envName: normalizedEnvName,
  outputPath,
  packageRoot,
  processEnv: process.env,
});

process.stdout.write(
  [
    `Teams app package created at ${packageResult.packageZipPath}`,
    `Manifest staged at ${packageResult.manifestPath}`,
  ].join("\n"),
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

    if (currentArg === "--output") {
      outputPath = argv[index + 1] ?? outputPath;
      index += 1;
      continue;
    }
  }

  return {
    envName,
    outputPath,
  };
}
