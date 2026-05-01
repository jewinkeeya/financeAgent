# Backend Workspace

本目录是仓库的后端工作区根目录。

- Python 依赖与测试入口使用本目录下的 `pyproject.toml`
- 数据库迁移入口使用本目录下的 `alembic.ini`
- 根目录 `make dev` / `make dev-api` 会在 uvicorn 启动前通过 `scripts/auto_migrate_on_startup.sh` 执行 `alembic upgrade heads`；迁移失败时后端进程不启动。需要临时跳过时设置 `KEEYA_AUTO_MIGRATE_ON_STARTUP=false`。
- API、worker、bot、domain、contracts、skills、prompts、tests 都统一收敛在本目录下
- Teams Bot webhook 当前挂在 `backend/api` 的 `POST /teams/bot/messages`
- 本地启动前复制 `backend/.env.example` 为 `backend/.env`，真实密钥和租户配置只保留在本机
- 若要让 Teams chat 真正回消息，需要在本机 `backend/.env` 填 `KEEYA_TEAMS_BOT_ID`、`KEEYA_TEAMS_BOT_APP_PASSWORD` 和 `KEEYA_PUBLIC_WEB_BASE_URL`
