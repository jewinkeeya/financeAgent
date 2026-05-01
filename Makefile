UV ?= uv
PNPM ?= pnpm
BACKEND_DIR ?= backend
FRONTEND_DIR ?= frontend
DEPLOY_BRANCH ?= develop
ECS_USER ?= root
ECS_HOST ?=
PROD_APP_DIR ?= /opt/keeya
PUBLIC_HEALTH_URL ?=
# LOG_LEVEL 是本地 dev 的项目级后端日志阈值，会同时传给 uvicorn 和应用 logger；
# LLM_DEBUG 只控制是否记录模型 request/response 内容，内容输出仍受 LOG_LEVEL 阈值约束。
LOG_LEVEL ?= info
LLM_DEBUG ?= true

.PHONY: install sync sync-py install-web lock test test-py test-web lint-py format-py typecheck-py stop-prod prod prod-api prod-web dev dev-api dev-web dev-web-sit dev-desktop dev-desktop-development dev-desktop-sit dev-desktop-production typecheck-desktop test-desktop build-desktop build-desktop-app build-desktop-app-development build-desktop-app-sit build-desktop-app-production build-desktop-dmg build-desktop-dmg-development build-desktop-dmg-sit build-desktop-dmg-production build-desktop-windows build-desktop-windows-development build-desktop-windows-sit build-desktop-windows-production build-web build-web-development build-web-sit build-web-production typecheck-web typecheck-teams-app test-teams-app build-teams-manifest build-teams-manifest-dev build-teams-manifest-prod build-teams-package build-teams-package-auto build-teams-package-dev build-teams-package-prod

install: sync

sync: sync-py install-web

sync-py:
	cd $(BACKEND_DIR) && $(UV) sync

install-web:
	cd $(FRONTEND_DIR) && $(PNPM) install

lock:
	cd $(BACKEND_DIR) && $(UV) lock

test: test-py test-web

test-py:
	cd $(BACKEND_DIR) && $(UV) run pytest

test-web:
	$(MAKE) build-web-production

lint-py:
	cd $(BACKEND_DIR) && $(UV) run ruff check .

format-py:
	cd $(BACKEND_DIR) && $(UV) run ruff format .

typecheck-py:
	cd $(BACKEND_DIR) && $(UV) run mypy

# stop-prod：清理旧 prod 进程占用的端口（8000 后端，4173 前端），保证重启后端口号固定。
# 中文注释：`@` 前缀抑制命令自身回显，仅输出中文提示；静默 kill 不存在 PID 时的错误。
stop-prod:
	@lsof -ti:8000 | xargs kill -9 2>/dev/null || true
	@lsof -ti:4173 | xargs kill -9 2>/dev/null || true
	@echo "旧端口进程已清理"

# prod 模式：生产构建前端 + 生产模式启动后端，绑定 0.0.0.0 供本机或局域网体验。
# prod 不启用热重载，启动速度比 dev 更快，行为与 ECS 部署一致。
# 中文注释：先 stop-prod 清端口再并发启动，保证每次重启端口号不变（8000/4173）；
# prod-api / prod-web 可独立调用，供公开仓库使用者按自己的部署系统编排。
prod: stop-prod
	$(MAKE) -j2 prod-web prod-api

prod-api:
	$(BACKEND_DIR)/scripts/with_env.sh -- sh -c '$(BACKEND_DIR)/scripts/auto_migrate_on_startup.sh && env KEEYA_LOG_LEVEL=$(LOG_LEVEL) KEEYA_LLM_DEBUG_LOGGING=$(LLM_DEBUG) $(UV) --project $(BACKEND_DIR) run uvicorn keeya_api.main:app --host 0.0.0.0 --port 8000 --log-level $(LOG_LEVEL) --app-dir $(BACKEND_DIR)/api/src'

prod-web:
	cd $(FRONTEND_DIR) && $(PNPM) web:build:production && $(PNPM) web:preview:production --host 0.0.0.0

# dev 模式：热重载开发，仅绑定本地。
dev:
	$(MAKE) -j2 dev-api dev-web

dev-api:
	$(BACKEND_DIR)/scripts/with_env.sh -- sh -c 'UV=$(UV) $(BACKEND_DIR)/scripts/auto_migrate_on_startup.sh && env KEEYA_LOG_LEVEL=$(LOG_LEVEL) KEEYA_LLM_DEBUG_LOGGING=$(LLM_DEBUG) $(UV) --project $(BACKEND_DIR) run uvicorn keeya_api.main:app --reload --log-level $(LOG_LEVEL)'

dev-web:
	cd $(FRONTEND_DIR) && $(PNPM) web:dev

dev-web-sit:
	cd $(FRONTEND_DIR) && $(PNPM) web:dev:sit

dev-desktop:
	cd $(FRONTEND_DIR) && $(PNPM) desktop:dev

dev-desktop-development:
	# 桌面 development 环境启动必须显式读取 KEEYA_DESKTOP_WEB_URL_DEVELOPMENT；
	# 本地调试端口只属于 dev-desktop / desktop:dev:local。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:dev:development

dev-desktop-sit:
	# 桌面 SIT 启动必须显式读取 KEEYA_DESKTOP_WEB_URL_SIT；
	# Tauri 会通过 --config 覆盖 build.devUrl，不再使用本地调试端口。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:dev:sit

dev-desktop-production:
	# 桌面 production 启动必须显式读取 KEEYA_DESKTOP_WEB_URL_PRODUCTION；
	# 本地生产预览应由 Web 自己的 preview 命令验证，不混入桌面环境 URL。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:dev:production

typecheck-desktop:
	# 桌面壳只承载 Tauri 宿主与打包配置；类型检查从根目录透出，
	# 避免调试桌面启动时还要记住 workspace filter 细节。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:typecheck

test-desktop:
	# 桌面启动脚本测试守住“已有 Web 则复用”和三套 Web 环境映射，
	# 避免后续改 Tauri 配置时又回到无条件启动前端。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:test

build-desktop: build-desktop-app

build-desktop-app: build-desktop-app-production

build-desktop-app-development:
	# development 桌面包复用 Web 的 build:development，适合本地验证开发环境变量。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:build:app:development

build-desktop-app-sit:
	# SIT 桌面包复用 Web 的 build:sit，适合联调/预发交付前验证。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:build:app:sit

build-desktop-app-production:
	# 默认桌面打包产出 macOS .app，避开 DMG 美化脚本对 Finder Apple Events 权限的依赖；
	# 如需分发用 DMG，请显式运行 build-desktop-dmg，项目内封装脚本同样不依赖 Finder 权限。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:build:app:production

build-desktop-dmg: build-desktop-dmg-production

build-desktop-dmg-development:
	# development DMG 先构建 development .app，再用项目内 hdiutil 脚本封装。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:build:dmg:development

build-desktop-dmg-sit:
	# SIT DMG 先构建 SIT .app，再用项目内 hdiutil 脚本封装。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:build:dmg:sit

build-desktop-dmg-production:
	# 默认 DMG 打包使用项目内的简易 hdiutil 封装脚本，不依赖 Finder Apple Events；
	# 如果需要带安装窗口布局的官方 Tauri DMG，可从 frontend 运行 desktop:build:dmg:tauri。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:build:dmg:production

build-desktop-windows: build-desktop-windows-production

build-desktop-windows-development:
	# Windows 安装包必须在 Windows 构建机上生成；该目标会同时请求 MSI 和 NSIS EXE。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:build:windows:development

build-desktop-windows-sit:
	# SIT Windows 安装包读取 KEEYA_DESKTOP_WEB_URL_SIT，对应 Web 的 build:sit。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:build:windows:sit

build-desktop-windows-production:
	# 生产 Windows 安装包读取 KEEYA_DESKTOP_WEB_URL_PRODUCTION，对应 Web 的 build:production。
	cd $(FRONTEND_DIR) && $(PNPM) desktop:build:windows:production

build-web: build-web-production

build-web-development:
	# development 构建用于验证 `.env.development` 与默认本地链路是否仍然可打包，
	# 避免根 Makefile 只保留一个 production alias，导致多环境脚本无法从仓库根直接触达。
	cd $(FRONTEND_DIR) && $(PNPM) web:build:development

build-web-sit:
	# SIT 构建对应 `.env.sit`，用于联调环境或预发环境验证；
	# 显式目标名可以减少“build-web 到底打哪套配置”的歧义。
	cd $(FRONTEND_DIR) && $(PNPM) web:build:sit

build-web-production:
	# production 构建继续作为根 Makefile 的默认 Web 打包入口，
	# 这样旧的 `make build-web` 习惯还能工作，同时内部实现切换到新的 mode 脚本。
	cd $(FRONTEND_DIR) && $(PNPM) web:build:production

typecheck-web:
	cd $(FRONTEND_DIR) && $(PNPM) web:typecheck

typecheck-teams-app:
	# Teams host shell 的类型检查也从根目录透出，避免每次手动拼接
	# `pnpm --dir frontend --filter teams-app ...`。
	cd $(FRONTEND_DIR) && $(PNPM) --filter teams-app typecheck

test-teams-app:
	# Teams app package 的 contract test 负责守住 manifest/icons/zip 产物；
	# 根目录目标只做编排，不在 Makefile 里复制测试逻辑。
	cd $(FRONTEND_DIR) && $(PNPM) --filter teams-app test

build-teams-manifest:
	# 默认 local manifest 对应本机联调环境，和 `package:build` 的默认口径保持一致。
	cd $(FRONTEND_DIR) && $(PNPM) --filter teams-app manifest:generate

build-teams-manifest-dev:
	# dev manifest 使用 `frontend/teams-app/env/.env.dev`，适合共享联调域名。
	cd $(FRONTEND_DIR) && $(PNPM) --filter teams-app manifest:generate:dev

build-teams-manifest-prod:
	# prod manifest 对应正式域名和正式 Teams app/bot 标识。
	cd $(FRONTEND_DIR) && $(PNPM) --filter teams-app manifest:generate:prod

build-teams-package:
	# local Teams sideload 包会输出到 `frontend/teams-app/package/keeya-teams-app.local.zip`。
	cd $(FRONTEND_DIR) && $(PNPM) --filter teams-app package:build

build-teams-package-auto:
	# 自动模式会先起本机 3000 的 dev tunnel、把公网地址回填到 teams-app/backend env，
	# 再生成 local Teams sideload 包，适合本地联调前的一键准备。
	cd $(FRONTEND_DIR) && $(PNPM) --filter teams-app package:build:auto

build-teams-package-dev:
	# dev Teams sideload 包会输出到 `frontend/teams-app/package/keeya-teams-app.dev.zip`。
	cd $(FRONTEND_DIR) && $(PNPM) --filter teams-app package:build:dev

build-teams-package-prod:
	# prod Teams sideload 包会输出到 `frontend/teams-app/package/keeya-teams-app.prod.zip`。
	cd $(FRONTEND_DIR) && $(PNPM) --filter teams-app package:build:prod
