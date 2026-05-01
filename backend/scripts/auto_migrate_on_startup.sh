#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
AUTO_MIGRATE="${KEEYA_AUTO_MIGRATE_ON_STARTUP:-true}"

case "${AUTO_MIGRATE}" in
  false|FALSE|0|off|OFF|no|NO)
    echo "startup migration skipped: KEEYA_AUTO_MIGRATE_ON_STARTUP=${AUTO_MIGRATE}"
    exit 0
    ;;
esac

UV_BIN="${UV:-uv}"
echo "running startup database migrations: alembic upgrade heads"
"${UV_BIN}" --project "${BACKEND_DIR}" run alembic -c "${BACKEND_DIR}/alembic.ini" upgrade heads
