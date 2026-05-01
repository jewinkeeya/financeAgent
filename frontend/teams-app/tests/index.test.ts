import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import {
  TEAMS_ENTITY_ID_QUERY_PARAM,
  TEAMS_HOST_QUERY_FLAG,
  TEAMS_LOCALE_QUERY_PARAM,
  TEAMS_LOGIN_HINT_QUERY_PARAM,
  TEAMS_THEME_QUERY_PARAM,
  buildTeamsAppManifest,
  buildTeamsAppLocalizationFiles,
  buildTeamsPersonalTabConfig,
  buildTeamsTabBootstrapQuery,
} from "../src/index";
import { loadTeamsAppEnv } from "../src/env";

describe("teams app manifest helpers", () => {
  it("builds hosted workspace tabs with Teams bootstrap placeholders and deduped valid domains", () => {
    const config = buildTeamsPersonalTabConfig({
      KEEYA_TEAMS_APP_ID: "11111111-1111-1111-1111-111111111111",
      KEEYA_TEAMS_BASE_URL: "https://keeya.example.com",
      KEEYA_TEAMS_VALID_DOMAINS: "keeya.example.com,cdn.keeya.example.com",
    });

    // 中文注释：当前 manifest 显式暴露 Approvals、Tasks 和 Settings 三个 hosted tabs，
    // 让 Teams 用户能从个人应用导航稳定进入审批、任务和配置入口。这里锁定启动
    // query 注入，而不是回到手写 manifest 的漂移状态。
    expect(config.staticTabs).toHaveLength(3);
    const approvalsUrl = new URL(
      config.staticTabs.find((tab) => tab.entityId === "keeya-approvals")?.contentUrl ?? "",
    );
    expect(approvalsUrl.origin).toBe("https://keeya.example.com");
    expect(approvalsUrl.pathname).toBe("/teams/approvals");
    expect(approvalsUrl.searchParams.get(TEAMS_HOST_QUERY_FLAG)).toBe("1");
    expect(approvalsUrl.searchParams.get(TEAMS_THEME_QUERY_PARAM)).toBe("{app.theme}");
    expect(approvalsUrl.searchParams.get(TEAMS_LOCALE_QUERY_PARAM)).toBe("{app.locale}");
    expect(approvalsUrl.searchParams.get(TEAMS_ENTITY_ID_QUERY_PARAM)).toBe("{page.id}");
    expect(approvalsUrl.searchParams.get(TEAMS_LOGIN_HINT_QUERY_PARAM)).toBe(
      "{user.loginHint}",
    );
    const tasksUrl = new URL(
      config.staticTabs.find((tab) => tab.entityId === "keeya-tasks")?.contentUrl ?? "",
    );

    expect(tasksUrl.origin).toBe("https://keeya.example.com");
    expect(tasksUrl.pathname).toBe("/teams/tasks");
    expect(tasksUrl.searchParams.get(TEAMS_HOST_QUERY_FLAG)).toBe("1");
    expect(tasksUrl.searchParams.get(TEAMS_THEME_QUERY_PARAM)).toBe("{app.theme}");
    expect(tasksUrl.searchParams.get(TEAMS_LOCALE_QUERY_PARAM)).toBe("{app.locale}");
    expect(tasksUrl.searchParams.get(TEAMS_ENTITY_ID_QUERY_PARAM)).toBe("{page.id}");
    expect(tasksUrl.searchParams.get(TEAMS_LOGIN_HINT_QUERY_PARAM)).toBe(
      "{user.loginHint}",
    );
    expect(config.validDomains).toEqual([
      "keeya.example.com",
      "cdn.keeya.example.com",
    ]);
  });

  it("maps validated config into a Teams personal app manifest with bot chat and hosted approvals/tasks/settings tabs", () => {
    const config = buildTeamsPersonalTabConfig({
      KEEYA_TEAMS_APP_ID: "11111111-1111-1111-1111-111111111111",
      KEEYA_TEAMS_APP_NAME: "Keeya Finance",
      KEEYA_TEAMS_BASE_URL: "https://keeya.example.com",
      KEEYA_TEAMS_BOT_ID: "22222222-2222-2222-2222-222222222222",
    });

    const manifest = buildTeamsAppManifest(config, "0.2.0");

    expect(manifest.id).toBe("11111111-1111-1111-1111-111111111111");
    expect(manifest.version).toBe("0.2.0");
    expect(manifest.bots).toEqual([
      {
        botId: "22222222-2222-2222-2222-222222222222",
        isNotificationOnly: false,
        scopes: ["personal"],
        supportsCalling: false,
        supportsFiles: true,
        supportsVideo: false,
      },
    ]);
    expect(manifest.staticTabs).toHaveLength(4);
    expect(manifest.staticTabs[0]).toEqual({
      entityId: "conversations",
      scopes: ["personal"],
    });
    expect(manifest.staticTabs[1]).toMatchObject({
      entityId: "keeya-approvals",
      name: "Approvals",
      websiteUrl: "https://keeya.example.com/teams/approvals",
    });
    expect(manifest.staticTabs[2]).toMatchObject({
      entityId: "keeya-tasks",
      name: "Tasks",
      websiteUrl: "https://keeya.example.com/teams/tasks",
    });
    expect(manifest.staticTabs.map((tab) => tab.entityId)).toContain("keeya-settings");
    // 中文注释：Teams 自定义应用上传要求包内同时携带 manifest 和两张图标；
    // 这里先把 manifest contract 固定下来，避免后续只生成 tabs/bot 配置却遗漏
    // sideload 必需的 `icons` 字段，导致测试包到了 Teams 端才失败。
    expect(manifest.icons).toEqual({
      color: "color.png",
      outline: "outline.png",
    });
  });

  it("declares English as the default manifest language and builds French localized tab labels", () => {
    const config = buildTeamsPersonalTabConfig({
      KEEYA_TEAMS_APP_ID: "11111111-1111-1111-1111-111111111111",
      KEEYA_TEAMS_APP_NAME: "Keeya Finance",
      KEEYA_TEAMS_BASE_URL: "https://keeya.example.com",
      KEEYA_TEAMS_BOT_ID: "22222222-2222-2222-2222-222222222222",
    });

    const manifest = buildTeamsAppManifest(config, "0.2.0");
    const localizationFiles = buildTeamsAppLocalizationFiles(manifest);

    // 中文注释：Teams manifest 默认语言必须保留在主 manifest 里，附加语言文件
    // 只承载法语覆盖值。这里同时锁定 bot chat 存在时 hosted tabs 的动态下标，
    // 避免后续 tab 顺序调整后 `staticTabs[n].name` 翻译错位。
    expect(manifest.localizationInfo).toEqual({
      defaultLanguageTag: "en",
      additionalLanguages: [
        {
          languageTag: "fr",
          file: "fr.json",
        },
      ],
    });
    expect(localizationFiles).toEqual({
      "fr.json": {
        $schema:
          "https://developer.microsoft.com/json-schemas/teams/v1.17/MicrosoftTeams.Localization.schema.json",
        "name.short": "Keeya Finance",
        "name.full": "Keeya Finance",
        "description.short": "Espace de travail des tâches financières Keeya.",
        "description.full":
          "Application personnelle Keeya Finance pour Teams avec chat bot, approbations, tâches et paramètres.",
        "staticTabs[1].name": "Approbations",
        "staticTabs[2].name": "Tâches",
        "staticTabs[3].name": "Paramètres",
      },
    });
  });

  it("ships a checked-in French manifest localization source file", () => {
    const frenchLocalizationSource = JSON.parse(
      readFileSync(new URL("../localization/fr.json", import.meta.url), "utf8"),
    ) as Record<string, string>;

    // 中文注释：语言文件必须在源码目录中可见，不能只存在于被 `.gitignore`
    // 忽略的 package 生成目录。这个测试守住“仓库里真的有法语源文件”这一点，
    // 最终上传包里的 `fr.json` 可以再由生成器按当前 manifest tab 下标重写。
    expect(frenchLocalizationSource["description.short"]).toBe(
      "Espace de travail des tâches financières Keeya.",
    );
    expect(frenchLocalizationSource["description.full"]).toBe(
      "Application personnelle Keeya Finance pour Teams avec chat bot, approbations, tâches et paramètres.",
    );
    expect(frenchLocalizationSource["name.short"]).toBe("Keeya Finance");
    expect(frenchLocalizationSource["name.full"]).toBe("Keeya Finance");
    expect(frenchLocalizationSource["staticTabs[1].name"]).toBe("Approbations");
    expect(frenchLocalizationSource["staticTabs[2].name"]).toBe("Tâches");
    expect(frenchLocalizationSource["staticTabs[3].name"]).toBe("Paramètres");
  });

  it("includes Teams SSO webApplicationInfo when the personal tab auto-login is configured", () => {
    const config = buildTeamsPersonalTabConfig({
      KEEYA_TEAMS_APP_ID: "11111111-1111-1111-1111-111111111111",
      KEEYA_TEAMS_BASE_URL: "https://keeya.example.com",
      KEEYA_TEAMS_SSO_APP_ID: "33333333-3333-3333-3333-333333333333",
    });

    const manifest = buildTeamsAppManifest(config, "0.2.0");

    expect(manifest.webApplicationInfo).toEqual({
      id: "33333333-3333-3333-3333-333333333333",
      resource: "api://keeya.example.com/33333333-3333-3333-3333-333333333333",
    });
    expect(manifest.permissions).toContain("identity");
  });

  it("derives Teams SSO resource from the tab host instead of a stale env value", () => {
    const config = buildTeamsPersonalTabConfig({
      KEEYA_TEAMS_APP_ID: "11111111-1111-1111-1111-111111111111",
      KEEYA_TEAMS_BASE_URL: "https://current-tunnel.example.com",
      KEEYA_TEAMS_BOT_ID: "22222222-2222-2222-2222-222222222222",
      KEEYA_TEAMS_SSO_APP_ID: "33333333-3333-3333-3333-333333333333",
      KEEYA_TEAMS_SSO_RESOURCE: "api://old-tunnel.example.com/33333333-3333-3333-3333-333333333333",
    });

    const manifest = buildTeamsAppManifest(config, "0.2.0");

    // 中文注释：本地 dev tunnel 会频繁换域名；manifest 的 SSO resource 必须跟随
    // 当前 tab host 派生，不能继续信任 env 里可能已经过期的手写 resource。
    // 同时带 Bot 的 Teams app 必须使用 `botid-<bot app id>` 作为 resource 后缀，
    // 否则 Teams SSO 会请求一个 Entra 里不存在的 resource principal。
    expect(manifest.webApplicationInfo).toEqual({
      id: "33333333-3333-3333-3333-333333333333",
      resource:
        "api://current-tunnel.example.com/botid-22222222-2222-2222-2222-222222222222",
    });
  });

  it("keeps the hosted workspace tab even when bot chat is not configured yet", () => {
    const config = buildTeamsPersonalTabConfig({
      KEEYA_TEAMS_APP_ID: "11111111-1111-1111-1111-111111111111",
      KEEYA_TEAMS_BASE_URL: "https://keeya.example.com",
    });

    const manifest = buildTeamsAppManifest(config, "0.2.0");

    expect(manifest.bots).toBeUndefined();
    expect(manifest.staticTabs.map((tab) => tab.entityId)).toEqual([
      "keeya-approvals",
      "keeya-tasks",
      "keeya-settings",
    ]);
  });

  it("fails fast when the Teams app id or base url is missing", () => {
    expect(() =>
      buildTeamsPersonalTabConfig({
        KEEYA_TEAMS_BASE_URL: "https://keeya.example.com",
      }),
    ).toThrow("KEEYA_TEAMS_APP_ID is required");

    expect(() =>
      buildTeamsPersonalTabConfig({
        KEEYA_TEAMS_APP_ID: "11111111-1111-1111-1111-111111111111",
      }),
    ).toThrow("KEEYA_TEAMS_BASE_URL is required");
  });

  it("keeps the bootstrap query helper stable for the web host bridge", () => {
    const params = new URLSearchParams(buildTeamsTabBootstrapQuery());

    expect(params.get(TEAMS_HOST_QUERY_FLAG)).toBe("1");
    expect(params.get(TEAMS_THEME_QUERY_PARAM)).toBe("{app.theme}");
    expect(params.get(TEAMS_LOCALE_QUERY_PARAM)).toBe("{app.locale}");
    expect(params.get(TEAMS_ENTITY_ID_QUERY_PARAM)).toBe("{page.id}");
    expect(params.get(TEAMS_LOGIN_HINT_QUERY_PARAM)).toBe("{user.loginHint}");
  });

  it("loads the requested Teams env file and lets shell values take final precedence", () => {
    const fixtureRoot = mkdtempSync(join(tmpdir(), "keeya-teams-app-env-"));
    const envRoot = join(fixtureRoot, "env");
    mkdirSync(envRoot, { recursive: true });

    writeFileSync(
      join(envRoot, ".env.dev"),
      [
        "# 中文注释：dev 环境只保留当前项目真正会消费的 Teams 配置。",
        "KEEYA_TEAMS_APP_ID=11111111-1111-1111-1111-111111111111",
        "KEEYA_TEAMS_BOT_ID=22222222-2222-2222-2222-222222222222",
        "KEEYA_TEAMS_BASE_URL=https://dev.keeya.example.com",
        "KEEYA_TEAMS_APP_NAME=Keeya Finance (Dev)",
        "",
      ].join("\n"),
      "utf8",
    );

    const loadedEnv = loadTeamsAppEnv({
      envName: "dev",
      packageRoot: fixtureRoot,
      processEnv: {
        KEEYA_TEAMS_BASE_URL: "https://shell.dev.keeya.example.com",
      },
    });

    expect(loadedEnv.KEEYA_TEAMS_APP_ID).toBe("11111111-1111-1111-1111-111111111111");
    expect(loadedEnv.KEEYA_TEAMS_BOT_ID).toBe("22222222-2222-2222-2222-222222222222");
    expect(loadedEnv.KEEYA_TEAMS_BASE_URL).toBe("https://shell.dev.keeya.example.com");
    expect(loadedEnv.KEEYA_TEAMS_APP_NAME).toBe("Keeya Finance (Dev)");
  });

  it("defaults to local mode so the current local Teams env file keeps working", () => {
    const fixtureRoot = mkdtempSync(join(tmpdir(), "keeya-teams-app-local-env-"));
    const envRoot = join(fixtureRoot, "env");
    mkdirSync(envRoot, { recursive: true });

    writeFileSync(
      join(envRoot, ".env.local"),
      [
        "KEEYA_TEAMS_APP_ID=33333333-3333-3333-3333-333333333333",
        "KEEYA_TEAMS_BOT_ID=44444444-4444-4444-4444-444444444444",
        "KEEYA_TEAMS_BASE_URL=https://local.keeya.example.com",
        "",
      ].join("\n"),
      "utf8",
    );

    const loadedEnv = loadTeamsAppEnv({
      packageRoot: fixtureRoot,
      processEnv: {},
    });

    expect(loadedEnv.KEEYA_TEAMS_APP_ID).toBe("33333333-3333-3333-3333-333333333333");
    expect(loadedEnv.KEEYA_TEAMS_BOT_ID).toBe("44444444-4444-4444-4444-444444444444");
    expect(loadedEnv.KEEYA_TEAMS_BASE_URL).toBe("https://local.keeya.example.com");
  });

  it("ships Teams env templates that declare the public personal app host fields", () => {
    const localEnv = readFileSync(
      new URL("../env/.env.local.example", import.meta.url),
      "utf8",
    );
    const devEnv = readFileSync(new URL("../env/.env.dev", import.meta.url), "utf8");
    const prodEnv = readFileSync(new URL("../env/.env.prod", import.meta.url), "utf8");

    expect(
      existsSync(new URL("../env/.env.local.example", import.meta.url)),
    ).toBe(true);

    for (const envFile of [localEnv, devEnv, prodEnv]) {
      expect(envFile).toContain("KEEYA_TEAMS_APP_ID=");
      expect(envFile).toContain("KEEYA_TEAMS_BOT_ID=");
      expect(envFile).toContain("KEEYA_TEAMS_BASE_URL=");
      expect(envFile).toContain("KEEYA_TEAMS_APP_NAME=");
      expect(envFile).toContain("KEEYA_TEAMS_VALID_DOMAINS=");
      expect(envFile).toContain("KEEYA_TEAMS_SSO_APP_ID=");
      expect(envFile).not.toContain("KEEYA_TEAMS_SSO_RESOURCE=");
      expect(envFile).toContain("KEEYA_TEAMS_PRIVACY_PATH=/privacy");
      expect(envFile).toContain("KEEYA_TEAMS_TERMS_PATH=/terms");
      expect(envFile).toContain("KEEYA_TEAMS_APPROVALS_PATH=/teams/approvals");
      expect(envFile).toContain("KEEYA_TEAMS_TASKS_PATH=/teams/tasks");
      expect(envFile).toContain("KEEYA_TEAMS_SETTINGS_PATH=/teams/settings");
      expect(envFile).toContain("KEEYA_TEAMS_WEBSITE_PATH=/teams/approvals");
      expect(envFile).toContain("KEEYA_TEAMS_MANIFEST_VERSION=1.17");
      expect(envFile).toContain("KEEYA_TEAMS_DEVELOPER_NAME=Keeya");
      expect(envFile).toContain("KEEYA_TEAMS_ACCENT_COLOR=#1D7F64");
    }

    expect(localEnv).toContain("KEEYA_TEAMS_APP_NAME=Keeya Finance (Local)");
    expect(devEnv).toContain("KEEYA_TEAMS_BASE_URL=https://dev-web.example.com/");
    expect(devEnv).toContain("KEEYA_TEAMS_APP_NAME=Keeya Finance (Dev)");
    expect(prodEnv).toContain("KEEYA_TEAMS_BASE_URL=https://app.example.com");
    expect(prodEnv).toContain("KEEYA_TEAMS_APP_NAME=Keeya Finance");
  });

  it("builds an upload-ready Teams app package zip with manifest and both required icons", () => {
    const packageRoot = fileURLToPath(new URL("..", import.meta.url));
    const outputRoot = mkdtempSync(join(tmpdir(), "keeya-teams-app-package-"));
    const outputPath = join(outputRoot, "keeya-teams-app.test.zip");

    // 中文注释：这个测试直接从最终用户会执行的 `package:build` 脚本入手，
    // 守住“命令可运行且 zip 内文件齐全”这条上传前置条件。这样即使后续内部实现
    // 改成新的 staging 目录或 CLI 结构，只要最终 Teams 测试包不完整，这里就会失败。
    execFileSync(
      "pnpm",
      [
        "--dir",
        packageRoot,
        "run",
        "package:build",
        "--",
        "--output",
        outputPath,
      ],
      {
        cwd: packageRoot,
        env: {
          ...process.env,
          KEEYA_TEAMS_APP_ID: "11111111-1111-1111-1111-111111111111",
          KEEYA_TEAMS_BOT_ID: "22222222-2222-2222-2222-222222222222",
          KEEYA_TEAMS_BASE_URL: "https://keeya.example.com",
          npm_package_version: "0.2.0",
        },
        stdio: "pipe",
      },
    );

    expect(existsSync(outputPath)).toBe(true);

    const manifestFromZip = JSON.parse(
      execFileSync("unzip", ["-p", outputPath, "manifest.json"], {
        cwd: packageRoot,
        encoding: "utf8",
      }),
    ) as {
      icons?: {
        color: string;
        outline: string;
      };
      localizationInfo?: {
        additionalLanguages: Array<{ file: string; languageTag: string }>;
        defaultLanguageTag: string;
      };
      staticTabs?: Array<{ entityId: string }>;
    };
    const frenchLocalizationFromZip = JSON.parse(
      execFileSync("unzip", ["-p", outputPath, "fr.json"], {
        cwd: packageRoot,
        encoding: "utf8",
      }),
    ) as Record<string, string>;
    const zipList = execFileSync("unzip", ["-l", outputPath], {
      cwd: packageRoot,
      encoding: "utf8",
    });

    expect(manifestFromZip.icons).toEqual({
      color: "color.png",
      outline: "outline.png",
    });
    expect(manifestFromZip.localizationInfo).toEqual({
      defaultLanguageTag: "en",
      additionalLanguages: [
        {
          languageTag: "fr",
          file: "fr.json",
        },
      ],
    });
    expect(manifestFromZip.staticTabs?.map((tab) => tab.entityId)).toContain("keeya-tasks");
    expect(frenchLocalizationFromZip["staticTabs[1].name"]).toBe("Approbations");
    expect(frenchLocalizationFromZip["staticTabs[2].name"]).toBe("Tâches");
    expect(frenchLocalizationFromZip["staticTabs[3].name"]).toBe("Paramètres");
    expect(frenchLocalizationFromZip["name.short"]).toBe("Keeya Finance");
    expect(frenchLocalizationFromZip["name.full"]).toBe("Keeya Finance");
    expect(zipList).toContain("manifest.json");
    expect(zipList).toContain("fr.json");
    expect(zipList).toContain("color.png");
    expect(zipList).toContain("outline.png");
  });
});
