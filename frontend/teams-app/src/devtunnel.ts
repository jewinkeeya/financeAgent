import { spawn, spawnSync } from "node:child_process";
import {
  closeSync,
  existsSync,
  mkdirSync,
  openSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import {
  buildDefaultTeamsAppPackageOutputPath,
  createTeamsAppPackage,
  type CreatedTeamsAppPackage,
} from "./package";

export interface SyncTunnelUrlIntoLocalEnvFilesInput {
  backendEnvPath: string;
  teamsEnvPath: string;
  tunnelUrl: string;
}

export interface StartLocalTeamsDevtunnelHostInput {
  devtunnelBinary?: string;
  hostLogPath: string;
  hostPidPath: string;
  localPort?: number;
  timeoutMs?: number;
  tunnelIdPath: string;
}

export interface StartedLocalTeamsDevtunnelHost {
  hostLogPath: string;
  hostPidPath: string;
  hostPid: number;
  tunnelId: string;
  tunnelDomain: string;
  tunnelUrl: string;
}

export interface BuildLocalTeamsPackageWithTunnelInput {
  backendRoot?: string;
  devtunnelBinary?: string;
  localPort?: number;
  outputPath?: string;
  packageRoot?: string;
  timeoutMs?: number;
}

export interface BuiltLocalTeamsPackageWithTunnelResult extends CreatedTeamsAppPackage {
  backendEnvPath: string;
  hostLogPath: string;
  hostPid: number;
  hostPidPath: string;
  teamsEnvPath: string;
  tunnelId: string;
  tunnelDomain: string;
  tunnelUrl: string;
}

const DEFAULT_LOCAL_WEB_PORT = 3000;
const DEFAULT_WAIT_TIMEOUT_MS = 30_000;
const DEFAULT_WAIT_INTERVAL_MS = 500;
const DEFAULT_DEVTUNNEL_LOG_FILE = "devtunnel.local.log";
const DEFAULT_DEVTUNNEL_PID_FILE = "devtunnel.local.pid";
const DEFAULT_DEVTUNNEL_ID_FILE = "devtunnel.local.tunnel-id";
const defaultPackageRoot = fileURLToPath(new URL("../", import.meta.url));

export async function buildLocalTeamsPackageWithTunnel(
  input: BuildLocalTeamsPackageWithTunnelInput = {},
): Promise<BuiltLocalTeamsPackageWithTunnelResult> {
  const packageRoot = resolve(input.packageRoot ?? defaultPackageRoot);
  const backendRoot = resolve(input.backendRoot ?? join(packageRoot, "..", "..", "backend"));
  const stateDirPath = join(packageRoot, "package");
  const hostLogPath = join(stateDirPath, DEFAULT_DEVTUNNEL_LOG_FILE);
  const hostPidPath = join(stateDirPath, DEFAULT_DEVTUNNEL_PID_FILE);
  const tunnelIdPath = join(stateDirPath, DEFAULT_DEVTUNNEL_ID_FILE);
  const teamsEnvPath = join(packageRoot, "env", ".env.local");
  const backendEnvPath = join(backendRoot, ".env");
  const localPort = input.localPort ?? DEFAULT_LOCAL_WEB_PORT;
  const outputPath = resolve(
    input.outputPath ?? buildDefaultTeamsAppPackageOutputPath(packageRoot, "local"),
  );

  // 中文注释：自动打包链路默认服务于“本机 Vite + 本机 backend/.env + local Teams manifest”。
  // 这里先显式校验本地 `/teams/tasks` 是否已经能从 `127.0.0.1:3000` 打开，
  // 这样一旦失败，用户会得到“先起前端服务”的直接反馈，而不是等到 tunnel/zip 阶段才看到模糊报错。
  await assertLocalTeamsWebReachable(localPort, input.timeoutMs ?? DEFAULT_WAIT_TIMEOUT_MS);

  const hostResult = await startLocalTeamsDevtunnelHost({
    devtunnelBinary: input.devtunnelBinary,
    hostLogPath,
    hostPidPath,
    localPort,
    timeoutMs: input.timeoutMs,
    tunnelIdPath,
  });

  syncTunnelUrlIntoLocalEnvFiles({
    backendEnvPath,
    teamsEnvPath,
    tunnelUrl: hostResult.tunnelUrl,
  });

  const packageResult = createTeamsAppPackage({
    envName: "local",
    outputPath,
    packageRoot,
    processEnv: process.env,
  });

  return {
    ...packageResult,
    backendEnvPath,
    hostLogPath: hostResult.hostLogPath,
    hostPid: hostResult.hostPid,
    hostPidPath: hostResult.hostPidPath,
    teamsEnvPath,
    tunnelId: hostResult.tunnelId,
    tunnelDomain: hostResult.tunnelDomain,
    tunnelUrl: hostResult.tunnelUrl,
  };
}

export async function startLocalTeamsDevtunnelHost(
  input: StartLocalTeamsDevtunnelHostInput,
): Promise<StartedLocalTeamsDevtunnelHost> {
  const localPort = input.localPort ?? DEFAULT_LOCAL_WEB_PORT;
  const timeoutMs = input.timeoutMs ?? DEFAULT_WAIT_TIMEOUT_MS;
  const devtunnelBinary = resolveDevtunnelBinary(input.devtunnelBinary);

  assertDevtunnelLoggedIn(devtunnelBinary);
  stopExistingDevtunnelHost({
    devtunnelBinary,
    hostPidPath: input.hostPidPath,
    tunnelIdPath: input.tunnelIdPath,
  });

  mkdirSync(dirname(input.hostLogPath), { recursive: true });
  rmSync(input.hostLogPath, { force: true });
  rmSync(input.tunnelIdPath, { force: true });

  const tunnelId = createAnonymousTunnel(devtunnelBinary);
  createTunnelPort(devtunnelBinary, tunnelId, localPort);
  writeFileSync(input.tunnelIdPath, `${tunnelId}\n`, "utf8");

  const logFileDescriptor = openSync(input.hostLogPath, "w");
  const hostProcess = spawn(devtunnelBinary, ["host", tunnelId], {
    detached: true,
    stdio: ["ignore", logFileDescriptor, logFileDescriptor],
  });
  closeSync(logFileDescriptor);

  if (!hostProcess.pid) {
    throw new Error("Failed to start devtunnel host process.");
  }

  hostProcess.unref();
  writeFileSync(input.hostPidPath, `${hostProcess.pid}\n`, "utf8");

  try {
    const hostOutput = await waitForHostLogOutput(input.hostLogPath, timeoutMs);
    const tunnelUrl = extractPreferredTunnelUrlFromHostOutput(hostOutput);

    await waitForTunnelTargetReachable(tunnelUrl, localPort, timeoutMs);

    return {
      hostLogPath: input.hostLogPath,
      hostPid: hostProcess.pid,
      hostPidPath: input.hostPidPath,
      tunnelId,
      tunnelDomain: extractTunnelDomain(tunnelUrl),
      tunnelUrl,
    };
  } catch (error) {
    stopProcessIfRunning(hostProcess.pid);
    rmSync(input.hostPidPath, { force: true });
    deleteTunnel(devtunnelBinary, tunnelId);
    rmSync(input.tunnelIdPath, { force: true });
    throw error;
  }
}

export function extractPreferredTunnelUrlFromHostOutput(source: string) {
  const allUrls = Array.from(source.matchAll(/https:\/\/[^\s,]+/gu), (match) => match[0]).filter(
    (url) => !url.includes("-inspect."),
  );
  const preferredUrl =
    allUrls.find((url) => {
      try {
        return new URL(url).port === "";
      } catch {
        return false;
      }
    }) ?? allUrls[0];

  if (!preferredUrl) {
    throw new Error(`Could not find a usable devtunnel URL in host output:\n${source}`);
  }

  return preferredUrl;
}

export function syncTunnelUrlIntoLocalEnvFiles(
  input: SyncTunnelUrlIntoLocalEnvFilesInput,
) {
  const tunnelDomain = extractTunnelDomain(input.tunnelUrl);
  const teamsEnvSource = readFileSync(input.teamsEnvPath, "utf8");
  const backendEnvSource = readFileSync(input.backendEnvPath, "utf8");
  const nextTeamsEnvSource = upsertEnvAssignment(
    upsertEnvAssignment(teamsEnvSource, {
      key: "KEEYA_TEAMS_BASE_URL",
      value: input.tunnelUrl,
    }),
    {
      key: "KEEYA_TEAMS_VALID_DOMAINS",
      value: tunnelDomain,
    },
  );
  const nextBackendEnvSource = upsertEnvAssignment(backendEnvSource, {
    key: "KEEYA_PUBLIC_WEB_BASE_URL",
    quoteStyle: '"',
    useExport: true,
    value: input.tunnelUrl,
  });

  // 中文注释：`frontend/teams-app/env/.env.local` 负责 manifest 与 tab host，
  // `backend/.env` 负责 Bot 里发回 Teams 的绝对链接。两处如果不同时更新，
  // 就会出现“manifest 打开的还是新地址，但 bot 按钮跳回旧地址”的割裂状态。
  writeFileSync(input.teamsEnvPath, ensureTrailingNewline(nextTeamsEnvSource), "utf8");
  writeFileSync(input.backendEnvPath, ensureTrailingNewline(nextBackendEnvSource), "utf8");
}

function assertDevtunnelLoggedIn(devtunnelBinary: string) {
  const loginStatus = spawnSync(devtunnelBinary, ["user", "show"], {
    encoding: "utf8",
  });

  if (loginStatus.status === 0 && loginStatus.stdout.includes("Logged in as")) {
    return;
  }

  throw new Error(
    [
      "Dev tunnel login is required before automatic Teams packaging.",
      `Run: ${devtunnelBinary} user login --use-device-code-auth`,
      loginStatus.stderr?.trim(),
      loginStatus.stdout?.trim(),
    ]
      .filter(Boolean)
      .join("\n"),
  );
}

function assertDevtunnelBinaryExists(candidate: string) {
  const versionResult = spawnSync(candidate, ["--version"], {
    encoding: "utf8",
  });

  return versionResult.status === 0;
}

async function assertLocalTeamsWebReachable(localPort: number, timeoutMs: number) {
  const targetUrl = `http://127.0.0.1:${localPort}/teams/tasks`;
  const deadline = Date.now() + timeoutMs;
  let lastErrorMessage = "";

  while (Date.now() < deadline) {
    try {
      const response = await fetch(targetUrl);

      if (response.ok) {
        return;
      }

      lastErrorMessage = `Received ${response.status} from ${targetUrl}`;
    } catch (error) {
      lastErrorMessage = error instanceof Error ? error.message : String(error);
    }

    await sleep(DEFAULT_WAIT_INTERVAL_MS);
  }

  throw new Error(
    [
      `Local Teams web host is not reachable at ${targetUrl}.`,
      "Start the frontend first with `make dev-web`.",
      lastErrorMessage,
    ]
      .filter(Boolean)
      .join("\n"),
  );
}

function createAnonymousTunnel(devtunnelBinary: string) {
  const createResult = spawnSync(devtunnelBinary, ["create", "-a", "-j"], {
    encoding: "utf8",
  });

  if (createResult.status !== 0) {
    throw new Error(
      [
        "Failed to create a dev tunnel for local Teams packaging.",
        createResult.stderr?.trim(),
        createResult.stdout?.trim(),
      ]
        .filter(Boolean)
        .join("\n"),
    );
  }

  const parsedResult = JSON.parse(createResult.stdout) as {
    tunnel?: { tunnelId?: string };
  };
  const tunnelId = parsedResult.tunnel?.tunnelId?.trim();

  if (!tunnelId) {
    throw new Error(`Dev tunnel create output did not include a tunnelId:\n${createResult.stdout}`);
  }

  return tunnelId;
}

function createTunnelPort(devtunnelBinary: string, tunnelId: string, localPort: number) {
  const portCreateResult = spawnSync(
    devtunnelBinary,
    ["port", "create", tunnelId, "-p", String(localPort), "--protocol", "auto", "-j"],
    {
      encoding: "utf8",
    },
  );

  if (portCreateResult.status === 0) {
    return;
  }

  throw new Error(
    [
      `Failed to create dev tunnel port ${localPort} for ${tunnelId}.`,
      portCreateResult.stderr?.trim(),
      portCreateResult.stdout?.trim(),
    ]
      .filter(Boolean)
      .join("\n"),
  );
}

function ensureTrailingNewline(source: string) {
  return source.endsWith("\n") ? source : `${source}\n`;
}

function extractTunnelDomain(tunnelUrl: string) {
  return new URL(tunnelUrl).host;
}

function resolveDevtunnelBinary(overridePath?: string) {
  const candidates = [
    overridePath,
    join(homedir(), ".local", "bin", "devtunnel"),
    "devtunnel",
  ].filter((candidate): candidate is string => Boolean(candidate?.trim()));

  for (const candidate of candidates) {
    if (assertDevtunnelBinaryExists(candidate)) {
      return candidate;
    }
  }

  throw new Error(
    "Could not find a usable `devtunnel` binary. Install it or pass --devtunnel-bin.",
  );
}

function stopExistingDevtunnelHost(input: {
  devtunnelBinary: string;
  hostPidPath: string;
  tunnelIdPath: string;
}) {
  if (existsSync(input.hostPidPath)) {
    const rawPid = readFileSync(input.hostPidPath, "utf8").trim();
    const parsedPid = Number(rawPid);

    if (Number.isFinite(parsedPid) && parsedPid > 0) {
      stopProcessIfRunning(parsedPid);
    }
  }

  if (existsSync(input.tunnelIdPath)) {
    deleteTunnel(input.devtunnelBinary, readFileSync(input.tunnelIdPath, "utf8").trim());
  }

  rmSync(input.hostPidPath, { force: true });
  rmSync(input.tunnelIdPath, { force: true });
}

function stopProcessIfRunning(pid: number) {
  try {
    process.kill(pid, 0);
  } catch {
    return;
  }

  try {
    process.kill(pid, "SIGTERM");
  } catch {
    // 中文注释：这里的终止动作只是为了收掉我们自己记录过的旧 host 进程。
    // 如果进程已经退出、PID 被系统回收，直接忽略即可，不把“清理旧状态失败”升级成主流程失败。
  }
}

function deleteTunnel(devtunnelBinary: string, tunnelId: string) {
  if (!tunnelId) {
    return;
  }

  spawnSync(devtunnelBinary, ["delete", tunnelId], {
    encoding: "utf8",
  });
}

async function waitForHostLogOutput(hostLogPath: string, timeoutMs: number) {
  const deadline = Date.now() + timeoutMs;
  let latestOutput = "";

  while (Date.now() < deadline) {
    if (existsSync(hostLogPath)) {
      latestOutput = readFileSync(hostLogPath, "utf8");

      if (latestOutput.includes("Connect via browser:")) {
        return latestOutput;
      }
    }

    await sleep(DEFAULT_WAIT_INTERVAL_MS);
  }

  throw new Error(
    [
      `Timed out waiting for devtunnel host output at ${hostLogPath}.`,
      latestOutput.trim(),
    ]
      .filter(Boolean)
      .join("\n"),
  );
}

async function waitForTunnelTargetReachable(
  tunnelUrl: string,
  localPort: number,
  timeoutMs: number,
) {
  const targetUrl = new URL("/teams/tasks", tunnelUrl).toString();
  const deadline = Date.now() + timeoutMs;
  let lastErrorMessage = "";

  while (Date.now() < deadline) {
    try {
      const response = await fetch(targetUrl);

      if (response.ok) {
        return;
      }

      lastErrorMessage = `Received ${response.status} from ${targetUrl}`;
    } catch (error) {
      lastErrorMessage = error instanceof Error ? error.message : String(error);
    }

    await sleep(DEFAULT_WAIT_INTERVAL_MS);
  }

  throw new Error(
    [
      `Timed out waiting for the public devtunnel URL to proxy local port ${localPort}.`,
      `Tunnel URL: ${tunnelUrl}`,
      lastErrorMessage,
    ]
      .filter(Boolean)
      .join("\n"),
  );
}

function sleep(milliseconds: number) {
  return new Promise((resolvePromise) => {
    setTimeout(resolvePromise, milliseconds);
  });
}

interface UpsertEnvAssignmentInput {
  key: string;
  quoteStyle?: '"' | "'";
  useExport?: boolean;
  value: string;
}

function upsertEnvAssignment(source: string, input: UpsertEnvAssignmentInput) {
  const lines = source.split(/\r?\n/gu);
  let didReplace = false;

  const nextLines = lines.map((line) => {
    const match = line.match(
      /^(?<indent>\s*)(?<exportPrefix>export\s+)?(?<key>[A-Za-z_][A-Za-z0-9_]*)=(?<value>.*)$/u,
    );

    if (!match?.groups || match.groups.key !== input.key) {
      return line;
    }

    didReplace = true;
    const rawValue = match.groups.value.trim();
    const quoteStyle = detectQuoteStyle(rawValue) ?? input.quoteStyle;
    const renderedValue = renderEnvValue(input.value, quoteStyle);

    return `${match.groups.indent ?? ""}${match.groups.exportPrefix ?? ""}${input.key}=${renderedValue}`;
  });

  if (didReplace) {
    return nextLines.join("\n");
  }

  const renderedValue = renderEnvValue(input.value, input.quoteStyle);
  const appendedLine = `${input.useExport ? "export " : ""}${input.key}=${renderedValue}`;

  return source.trimEnd() ? `${source.trimEnd()}\n${appendedLine}` : appendedLine;
}

function detectQuoteStyle(value: string) {
  if (value.startsWith('"') && value.endsWith('"')) {
    return '"' as const;
  }

  if (value.startsWith("'") && value.endsWith("'")) {
    return "'" as const;
  }

  return undefined;
}

function renderEnvValue(value: string, quoteStyle?: '"' | "'") {
  return quoteStyle ? `${quoteStyle}${value}${quoteStyle}` : value;
}
