import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { buildLocalTeamsPackageWithTunnel } from "../devtunnel";

const packageRoot = fileURLToPath(new URL("../../", import.meta.url));
const cliArgs = parseCliArgs(process.argv.slice(2));
const buildResult = await buildLocalTeamsPackageWithTunnel({
  devtunnelBinary: cliArgs.devtunnelBinary,
  localPort: cliArgs.localPort,
  outputPath: cliArgs.outputPath
    ? resolve(packageRoot, cliArgs.outputPath)
    : undefined,
  packageRoot,
});

process.stdout.write(
  [
    `Dev tunnel ID: ${buildResult.tunnelId}`,
    `Dev tunnel URL: ${buildResult.tunnelUrl}`,
    `Teams env updated: ${buildResult.teamsEnvPath}`,
    `Backend env updated: ${buildResult.backendEnvPath}`,
    `Dev tunnel log: ${buildResult.hostLogPath}`,
    `Dev tunnel PID file: ${buildResult.hostPidPath}`,
    `Teams app package created at ${buildResult.packageZipPath}`,
  ].join("\n"),
);

function parseCliArgs(argv: string[]) {
  let devtunnelBinary: string | undefined;
  let localPort: number | undefined;
  let outputPath: string | undefined;

  for (let index = 0; index < argv.length; index += 1) {
    const currentArg = argv[index];

    if (currentArg === "--devtunnel-bin") {
      devtunnelBinary = argv[index + 1] ?? devtunnelBinary;
      index += 1;
      continue;
    }

    if (currentArg === "--port") {
      const parsedPort = Number(argv[index + 1] ?? localPort);

      if (Number.isFinite(parsedPort) && parsedPort > 0) {
        localPort = parsedPort;
      }

      index += 1;
      continue;
    }

    if (currentArg === "--output") {
      outputPath = argv[index + 1] ?? outputPath;
      index += 1;
    }
  }

  return {
    devtunnelBinary,
    localPort,
    outputPath,
  };
}
