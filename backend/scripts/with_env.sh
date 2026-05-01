#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
ENV_FILE="${KEEYA_ENV_FILE:-${BACKEND_DIR}/.env}"

usage() {
  cat >&2 <<'USAGE'
Usage: backend/scripts/with_env.sh [--env-file PATH] -- COMMAND [ARGS...]

Loads backend/.env by default, exports every variable, then execs COMMAND.
Copy backend/.env.example to backend/.env before running local services.
USAGE
}

if [[ "${1:-}" == "--env-file" ]]; then
  if [[ $# -lt 3 ]]; then
    usage
    exit 64
  fi
  ENV_FILE="$2"
  shift 2
fi

if [[ "${1:-}" == "--" ]]; then
  shift
fi

if [[ $# -eq 0 ]]; then
  usage
  exit 64
fi

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "env file not found: ${ENV_FILE}" >&2
  echo "copy ${BACKEND_DIR}/.env.example to ${BACKEND_DIR}/.env and fill local values, or pass --env-file PATH" >&2
  exit 66
fi

# 这里使用 shell source 而不是在 Python 进程里重复实现 dotenv 解析，
# 让 API、worker runtime、Alembic migration 都复用同一条启动入口。脚本只加载并
# exec 目标命令，不打印任何变量值，避免私有仓库阶段把 DB 密码或 AI Key 写进日志。
set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a

exec "$@"
