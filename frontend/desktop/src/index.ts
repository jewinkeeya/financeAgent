export type DesktopShellConfig = {
  appName: string;
  localDevUrlFallback: string;
  productionEntry: string;
  nativeProjectDir: string;
  ownsBusinessUi: false;
  responsibilities: readonly string[];
  webUrlEnvKeys: {
    development: string;
    local: string;
    production: string;
    sit: string;
  };
};

// 中文注释：桌面壳元数据只描述宿主边界和 URL 配置入口；
// `localhost:3000` 只是 local debug fallback，development/SIT/production
// 必须通过对应环境变量注入真实 Web 地址，避免把本地端口误当跨环境默认值。
export const desktopShellConfig: DesktopShellConfig = {
  appName: "Keeya Finance Desktop",
  localDevUrlFallback: "http://localhost:3000",
  productionEntry: "../web/dist",
  nativeProjectDir: "src-tauri",
  ownsBusinessUi: false,
  responsibilities: ["window", "deeplink", "host-permissions", "packaging"],
  webUrlEnvKeys: {
    development: "KEEYA_DESKTOP_WEB_URL_DEVELOPMENT",
    local: "KEEYA_DESKTOP_WEB_URL_LOCAL",
    production: "KEEYA_DESKTOP_WEB_URL_PRODUCTION",
    sit: "KEEYA_DESKTOP_WEB_URL_SIT",
  },
};
