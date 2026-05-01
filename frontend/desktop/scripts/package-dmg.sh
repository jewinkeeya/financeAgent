#!/usr/bin/env bash
set -euo pipefail

# 这个脚本只负责把已经生成的 macOS .app 重新封装成一个简单 DMG；
# 它刻意不调用 Tauri/create-dmg 的 Finder AppleScript 美化步骤，因为 Codex、
# CI 或未授权的终端环境无法稳定获得 Finder Apple Events 权限。
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TAURI_CONF="${ROOT_DIR}/src-tauri/tauri.conf.json"

# DMG 只在 macOS 上生成；这里支持 `--mode` 是为了让 package.json 不再依赖
# `KEY=value command` 这种 Windows shell 不兼容写法，保持桌面端脚本入口一致。
DESKTOP_WEB_MODE="${KEEYA_DESKTOP_WEB_MODE:-production}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode)
      if [[ $# -lt 2 ]]; then
        echo "Missing value for --mode." >&2
        exit 1
      fi
      DESKTOP_WEB_MODE="$2"
      shift 2
      ;;
    --mode=*)
      DESKTOP_WEB_MODE="${1#--mode=}"
      shift
      ;;
    *)
      echo "Unsupported package-dmg argument: $1" >&2
      echo "Usage: ./scripts/package-dmg.sh [--mode development|sit|production]" >&2
      exit 1
      ;;
  esac
done

# 产品名和版本继续以 Tauri 配置为真相源，避免 package.json、Cargo.toml
# 和 tauri.conf.json 之间出现打包文件名漂移。
PRODUCT_NAME="$(node -e "const c = require(process.argv[1]); process.stdout.write(c.productName);" "${TAURI_CONF}")"
APP_VERSION="$(node -e "const c = require(process.argv[1]); process.stdout.write(c.version);" "${TAURI_CONF}")"

# Tauri 在 Apple Silicon 上的 DMG 命名使用 aarch64；这里保持一致，便于
# 后续人工替换为官方 Tauri DMG 时不改变下游查找路径。
SYSTEM_ARCH="$(uname -m)"
if [[ "${SYSTEM_ARCH}" == "arm64" ]]; then
  DMG_ARCH="aarch64"
else
  DMG_ARCH="${SYSTEM_ARCH}"
fi

APP_PATH="${ROOT_DIR}/src-tauri/target/release/bundle/macos/${PRODUCT_NAME}.app"
DMG_DIR="${ROOT_DIR}/src-tauri/target/release/bundle/dmg"

# 桌面 development / SIT / production 现在复用 Web 端对应 build mode；
# DMG 文件名也要体现非生产环境，避免开发包或联调包覆盖并伪装成生产包。
# production 保持历史文件名不加后缀，兼容已经依赖默认产物路径的人工流程。
case "${DESKTOP_WEB_MODE}" in
  development | sit | production) ;;
  test) DESKTOP_WEB_MODE="sit" ;;
  *)
    echo "Unsupported desktop web mode for DMG packaging: ${DESKTOP_WEB_MODE}" >&2
    echo "Expected development, sit, production, or test as an alias for sit." >&2
    exit 1
    ;;
esac

if [[ "${DESKTOP_WEB_MODE}" == "production" ]]; then
  DMG_MODE_SUFFIX=""
else
  DMG_MODE_SUFFIX="_${DESKTOP_WEB_MODE}"
fi

DMG_PATH="${DMG_DIR}/${PRODUCT_NAME}_${APP_VERSION}${DMG_MODE_SUFFIX}_${DMG_ARCH}.dmg"

if [[ ! -d "${APP_PATH}" ]]; then
  echo "Missing app bundle: ${APP_PATH}" >&2
  echo "Run pnpm build:app before packaging the DMG." >&2
  exit 1
fi

mkdir -p "${DMG_DIR}"
STAGING_DIR="$(mktemp -d)"

# 清理临时目录，避免失败时把应用副本留在 /tmp；实际产物只保留在 bundle/dmg。
cleanup() {
  rm -rf "${STAGING_DIR}"
}
trap cleanup EXIT

cp -R "${APP_PATH}" "${STAGING_DIR}/${PRODUCT_NAME}.app"
ln -s /Applications "${STAGING_DIR}/Applications"

hdiutil create \
  -volname "${PRODUCT_NAME}" \
  -srcfolder "${STAGING_DIR}" \
  -ov \
  -format UDZO \
  "${DMG_PATH}"

echo "DMG written to: ${DMG_PATH}"
