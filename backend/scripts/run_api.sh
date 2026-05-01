#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

# API 本地启动从 backend/.env 注入数据库与 AI provider 配置后，先执行
# Alembic heads 自动迁移，再启动 uvicorn；迁移失败时脚本直接失败，避免代码和表结构不一致。
cd "${BACKEND_DIR}"
"${SCRIPT_DIR}/with_env.sh" -- "${SCRIPT_DIR}/auto_migrate_on_startup.sh"
exec "${SCRIPT_DIR}/with_env.sh" -- uv run uvicorn keeya_api.main:app --reload
