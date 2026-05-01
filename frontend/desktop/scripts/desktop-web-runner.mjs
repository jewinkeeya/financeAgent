#!/usr/bin/env node

import { spawn } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const DEFAULT_LOCAL_WEB_URL = "http://localhost:3000";
const DEFAULT_PROBE_TIMEOUT_MS = 1200;

const DESKTOP_WEB_MODE_ALIASES = new Map([
  ["local", "local"],
  ["localhost", "local"],
  ["dev", "development"],
  ["development", "development"],
  ["sit", "sit"],
  ["test", "sit"],
  ["testing", "sit"],
  ["prod", "production"],
  ["production", "production"],
]);
const WEB_URL_ENV_BY_MODE = {
  development: "KEEYA_DESKTOP_WEB_URL_DEVELOPMENT",
  local: "KEEYA_DESKTOP_WEB_URL_LOCAL",
  production: "KEEYA_DESKTOP_WEB_URL_PRODUCTION",
  sit: "KEEYA_DESKTOP_WEB_URL_SIT",
};

function parseEnvFile(content) {
  return content.split(/\r?\n/u).reduce((values, line) => {
    const trimmedLine = line.trim();

    if (!trimmedLine || trimmedLine.startsWith("#")) {
      return values;
    }

    const match = trimmedLine.match(/^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$/u);

    if (!match) {
      return values;
    }

    const [, key, rawValue] = match;
    const value = rawValue.trim();
    const unquotedValue =
      (value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))
        ? value.slice(1, -1)
        : value;

    return {
      ...values,
      [key]: unquotedValue,
    };
  }, {});
}

function readEnvFile(filePath) {
  if (!existsSync(filePath)) {
    return {};
  }

  return parseEnvFile(readFileSync(filePath, "utf8"));
}

// 中文注释：桌面端地址既支持 CI/终端直接 export，也支持在 frontend/desktop/env/desktop.env
// 用一个可跟踪文件集中声明 development/SIT/production 三套地址；真实环境变量始终最高优先级。
export function loadDesktopEnv(options = {}) {
  const cwd = options.cwd ?? process.cwd();
  const baseEnv = options.baseEnv ?? process.env;
  const envDir = path.join(cwd, "env");
  const fileEnv = [
    "desktop.env",
    "desktop.local.env",
    ".env.local",
  ].reduce(
    (values, filename) => ({
      ...values,
      ...readEnvFile(path.join(envDir, filename)),
    }),
    {},
  );

  return {
    ...fileEnv,
    ...baseEnv,
  };
}

// 中文注释：桌面壳只负责复用或拉起 Web 运行时，不重新定义环境语义。
// 这里把人类常说的 test/testing 收敛到 Web 端已有的 sit mode，避免桌面端
// 额外发明一套“测试环境”命名。
export function normalizeDesktopWebMode(value, options = {}) {
  const defaultMode = options.defaultMode ?? "local";
  const rawMode = String(value ?? "").trim().toLowerCase();
  const modeToNormalize = rawMode || String(defaultMode).trim().toLowerCase();
  const normalizedMode = DESKTOP_WEB_MODE_ALIASES.get(modeToNormalize);

  if (!normalizedMode) {
    throw new Error(
      `Unsupported desktop web mode "${modeToNormalize}". Expected development, sit, production, or test as an alias for sit.`,
    );
  }

  return normalizedMode;
}

// 中文注释：Tauri devUrl 和 Web dev server 必须使用同一个端口；端口从 URL
// 解析而不是在命令里写死，后续若桌面端改成本地其它端口，启动和探测逻辑会一起跟随。
export function parsePortFromDevUrl(devUrl) {
  const parsedUrl = new URL(devUrl);

  if (parsedUrl.port) {
    return parsedUrl.port;
  }

  return parsedUrl.protocol === "https:" ? "443" : "80";
}

function readConfiguredWebUrl(env, mode) {
  const explicitUrl = String(env.KEEYA_DESKTOP_WEB_URL ?? "").trim();
  const modeSpecificUrl = String(env[WEB_URL_ENV_BY_MODE[mode]] ?? "").trim();
  const legacyLocalUrl = mode === "local" ? String(env.KEEYA_DESKTOP_DEV_URL ?? "").trim() : "";

  return explicitUrl || modeSpecificUrl || legacyLocalUrl;
}

function assertRealConfiguredWebUrl(webUrl, envKey) {
  const parsedUrl = new URL(webUrl);
  const hostname = parsedUrl.hostname.toLowerCase();
  const placeholderTokens = ["example", "replace", "your-", "todo"];
  const isPlaceholderHost =
    hostname.endsWith(".example") ||
    placeholderTokens.some((token) => webUrl.toLowerCase().includes(token));

  if (isPlaceholderHost) {
    throw new Error(
      `Replace ${envKey} with the real Web frontend address before starting or packaging desktop. Current placeholder value: ${webUrl}`,
    );
  }
}

// 中文注释：桌面窗口加载的 Web URL 是环境契约，不再由 tauri.conf.json 写死。
// local 是唯一允许默认到 localhost 的模式；development/SIT/production 必须由
// 环境变量显式提供各自 Web 地址，避免把本地调试端口误发布到其它环境。
export function resolveDesktopWebRuntimeConfig(options = {}) {
  const baseEnv = options.env ?? process.env;
  const initialMode = normalizeDesktopWebMode(options.mode ?? baseEnv.KEEYA_DESKTOP_WEB_MODE);
  const env =
    options.loadEnvFiles === false
      ? baseEnv
      : loadDesktopEnv({ baseEnv, cwd: options.cwd, mode: initialMode });
  const mode = normalizeDesktopWebMode(options.mode ?? env.KEEYA_DESKTOP_WEB_MODE);
  const configuredWebUrl = readConfiguredWebUrl(env, mode);
  const webUrl = configuredWebUrl || (mode === "local" ? DEFAULT_LOCAL_WEB_URL : "");

  if (!webUrl) {
    throw new Error(
      `Missing ${WEB_URL_ENV_BY_MODE[mode]} for desktop ${mode} mode. Set ${WEB_URL_ENV_BY_MODE[mode]} to the Web frontend address for this environment.`,
    );
  }

  if (mode !== "local") {
    assertRealConfiguredWebUrl(webUrl, WEB_URL_ENV_BY_MODE[mode]);
  }

  return {
    managesLocalWebServer: mode === "local",
    mode,
    webUrl,
  };
}

function command(commandName, args) {
  return {
    args,
    command: commandName,
  };
}

// 中文注释：本地调试才由桌面脚本管理 Vite dev server；development/SIT/production
// 使用各自配置的 Web 地址，由对应环境的部署入口负责服务页面，桌面壳不再本地代跑。
export function createDevStartPlan(options = {}) {
  const runtimeConfig = resolveDesktopWebRuntimeConfig(options);
  const mode = runtimeConfig.mode;
  const webUrl = runtimeConfig.webUrl;
  const port = parsePortFromDevUrl(webUrl);
  const managesLocalWebServer = runtimeConfig.managesLocalWebServer;
  const devScriptByMode = {
    local: "dev",
    development: "dev",
    production: "preview:production",
    sit: "dev:sit",
  };
  const serverCommand = managesLocalWebServer
    ? command("pnpm", ["--filter", "web", devScriptByMode[mode], "--port", port])
    : null;
  const preflightCommand =
    managesLocalWebServer && mode === "production"
      ? command("pnpm", ["--filter", "web", "build:production"])
      : null;

  return {
    devUrl: webUrl,
    managesLocalWebServer,
    mode,
    port,
    preflightCommand,
    serverCommand,
    webUrl,
  };
}

// 中文注释：桌面打包不直接调用 Vite，而是委托 Web 包自己的 build:* 脚本；
// 这样 development、sit、production 三套 env 文件与 Web 端打包入口保持同源。
export function createBuildPlan(options = {}) {
  const mode = normalizeDesktopWebMode(options.mode, { defaultMode: "production" });
  const webBuildMode = mode === "local" ? "development" : mode;

  return {
    buildCommand: command("pnpm", ["--filter", "web", `build:${webBuildMode}`]),
    mode,
  };
}

// 中文注释：Tauri CLI 自身必须收到 build.devUrl 覆盖值，否则 beforeDevCommand
// 即使按环境启动/跳过 Web，窗口仍会读取 tauri.conf.json 里的静态地址。
// 通过 --config 传入最小覆盖 JSON，可以保留主配置文件的窗口、权限和 bundle 配置。
export function createTauriCommandPlan(options = {}) {
  const action = options.action ?? "dev";
  const env = options.env ?? process.env;
  const defaultMode = action === "build" ? "production" : undefined;
  const runtimeConfig = resolveDesktopWebRuntimeConfig({
    cwd: options.cwd,
    env,
    mode: options.mode ?? env.KEEYA_DESKTOP_WEB_MODE ?? defaultMode,
  });
  const configOverride =
    action === "dev"
      ? { build: { devUrl: runtimeConfig.webUrl } }
      : { build: { frontendDist: runtimeConfig.webUrl } };
  const passThroughArgs = options.passThroughArgs ?? [];

  return {
    args: [action, "--config", JSON.stringify(configOverride), ...passThroughArgs],
    command: "tauri",
    env: {
      ...env,
      KEEYA_DESKTOP_DEV_URL: runtimeConfig.webUrl,
      KEEYA_DESKTOP_WEB_MODE: runtimeConfig.mode,
    },
    runtimeConfig,
  };
}

// 中文注释：package.json 里的 `KEY=value command` 在 Windows shell 下不可移植，
// 所以 runner 自己解析 `--mode <env>`，其余参数原样透传给 Tauri CLI。
export function parseRunnerArgs(args) {
  const passThroughArgs = [];
  let mode = null;

  for (let index = 0; index < args.length; index += 1) {
    const arg = args[index];

    if (arg === "--mode") {
      mode = args[index + 1] ?? null;
      index += 1;
      continue;
    }

    if (arg.startsWith("--mode=")) {
      mode = arg.slice("--mode=".length);
      continue;
    }

    passThroughArgs.push(arg);
  }

  return {
    mode,
    passThroughArgs,
  };
}

// 中文注释：启动桌面前只判断 devUrl 是否已有 HTTP 响应；只要有响应就认为
// Web 前端已经由用户、Makefile 或其它终端管理，避免 Tauri 每次再启动一份。
// 这里不强行校验具体 mode，因为 Vite dev/preview 页面没有稳定的跨环境探针。
export async function shouldStartWebServer(options = {}) {
  const devUrl = options.devUrl ?? DEFAULT_LOCAL_WEB_URL;
  const fetchImpl = options.fetchImpl ?? globalThis.fetch;
  const timeoutMs = options.timeoutMs ?? DEFAULT_PROBE_TIMEOUT_MS;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);

  try {
    const response = await fetchImpl(devUrl, {
      cache: "no-store",
      method: "HEAD",
      signal: controller.signal,
    });
    const status = Number(response?.status);
    const serverResponded = Boolean(response?.ok || (status > 0 && status < 500));

    return !serverResponded;
  } catch {
    return true;
  } finally {
    clearTimeout(timeout);
  }
}

// 中文注释：Tauri 的 beforeDevCommand / beforeBuildCommand 最终都通过这里执行
// Web workspace 命令；保留 stdio 透传，让 Vite、pnpm 或构建失败能直接出现在
// 调用终端里，避免桌面壳吞掉真正的前端启动/打包错误。
export function runCommand(commandSpec, options = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(commandSpec.command, commandSpec.args, {
      env: options.env ?? process.env,
      stdio: options.stdio ?? "inherit",
    });

    child.once("error", reject);
    child.once("exit", (code, signal) => {
      if (code === 0) {
        resolve();
        return;
      }

      reject(
        new Error(
          `${commandSpec.command} ${commandSpec.args.join(" ")} failed with ${
            signal ? `signal ${signal}` : `exit code ${code}`
          }.`,
        ),
      );
    });
  });
}

// 中文注释：dev 动作先做端口探测；已有前端时直接返回 0，让 Tauri 继续打开窗口。
// 未探测到前端时才按 mode 拉起对应 Web server，production 预览还会先生成 dist。
async function runDevCommand() {
  const plan = createDevStartPlan({
    env: process.env,
    mode: process.env.KEEYA_DESKTOP_WEB_MODE,
  });

  if (!plan.managesLocalWebServer) {
    console.log(
      `[desktop] Using ${plan.mode} Web frontend at ${plan.webUrl}; skipped local startup.`,
    );
    return;
  }

  const shouldStart = await shouldStartWebServer({ devUrl: plan.devUrl });

  if (!shouldStart) {
    console.log(
      `[desktop] Reusing existing Web frontend at ${plan.devUrl}; skipped ${plan.mode} startup.`,
    );
    return;
  }

  if (plan.preflightCommand) {
    console.log(`[desktop] Preparing ${plan.mode} Web frontend before desktop startup.`);
    await runCommand(plan.preflightCommand);
  }

  console.log(`[desktop] Starting ${plan.mode} Web frontend for Tauri at ${plan.devUrl}.`);
  await runCommand(plan.serverCommand);
}

// 中文注释：build 动作只关心打包前的 Web dist 生成，具体 development/sit/production
// 由 package script 注入的 KEEYA_DESKTOP_WEB_MODE 决定，Tauri 后续仍读取同一个 dist。
async function runBuildCommand() {
  const plan = createBuildPlan({
    mode: process.env.KEEYA_DESKTOP_WEB_MODE,
  });

  console.log(`[desktop] Building ${plan.mode} Web frontend for desktop packaging.`);
  await runCommand(plan.buildCommand);
}

async function runTauriDevCommand() {
  const runnerArgs = parseRunnerArgs(process.argv.slice(3));
  const plan = createTauriCommandPlan({
    action: "dev",
    env: process.env,
    mode: runnerArgs.mode ?? process.env.KEEYA_DESKTOP_WEB_MODE,
    passThroughArgs: runnerArgs.passThroughArgs,
  });

  console.log(
    `[desktop] Opening ${plan.runtimeConfig.mode} Web frontend at ${plan.runtimeConfig.webUrl}.`,
  );
  await runCommand(plan, { env: plan.env });
}

// 中文注释：打包出来的桌面包最终加载 `frontendDist`，因此测试/生产包也必须
// 注入各自 Web 地址；否则即使 beforeBuildCommand 跑了对应 Web build，Tauri
// 仍会按主配置里的默认 frontendDist 行为生成错误目标的安装包。
async function runTauriBuildCommand() {
  const runnerArgs = parseRunnerArgs(process.argv.slice(3));
  const plan = createTauriCommandPlan({
    action: "build",
    env: process.env,
    mode: runnerArgs.mode ?? process.env.KEEYA_DESKTOP_WEB_MODE,
    passThroughArgs: runnerArgs.passThroughArgs,
  });

  console.log(
    `[desktop] Packaging ${plan.runtimeConfig.mode} desktop app for Web frontend ${plan.runtimeConfig.webUrl}.`,
  );
  await runCommand(plan, { env: plan.env });
}

// 中文注释：该文件同时服务单元测试和 CLI；只有直接由 node 执行时才触发副作用，
// 被测试导入时只暴露纯函数，避免测试阶段误启动 Vite 或执行真实打包。
function isMainModule() {
  return path.resolve(process.argv[1] ?? "") === fileURLToPath(import.meta.url);
}

if (isMainModule()) {
  const action = process.argv[2] ?? "dev";

  try {
    if (action === "dev") {
      await runDevCommand();
    } else if (action === "tauri-dev") {
      await runTauriDevCommand();
    } else if (action === "tauri-build") {
      await runTauriBuildCommand();
    } else if (action === "build") {
      await runBuildCommand();
    } else {
      throw new Error(`Unsupported desktop web runner action "${action}".`);
    }
  } catch (error) {
    console.error(error instanceof Error ? error.message : error);
    process.exitCode = 1;
  }
}
