# Finance Agent

Finance Agent is a code-first finance operations demo. The repository contains a FastAPI backend, async worker runtime, shared prompt/skill packages, and React delivery surfaces for browser, desktop, and Microsoft Teams.

## Workspace

```text
backend/
  api/          FastAPI service
  worker/       Async worker runtime
  teams-bot/    Teams Bot runtime adapter
  domain/       Shared backend domain model and constants
  contracts/    Python shared contracts
  skills/       Runtime skill modules and tool implementations
  prompts/      Prompt templates and assembly guidance
  migrations/   Alembic migrations and schema
  tests/        Backend tests and fixtures
frontend/
  web/          Vite + React SPA
  desktop/      Tauri desktop host shell
  teams-app/    Microsoft Teams App manifest/package builder
  ui/           Shared UI package
  contracts/    TypeScript shared contracts
```

## Requirements

- Python matching `.python-version`
- `uv`
- Node.js 22 or newer
- `pnpm` 10.28.1 or newer
- PostgreSQL for the full backend runtime
- Rust toolchain only when building the Tauri desktop app

## Quick Start

Install dependencies:

```bash
make install
```

Create local backend configuration:

```bash
cp backend/.env.example backend/.env
```

Edit `backend/.env` with your local database and provider settings. The example defaults keep external AI/OCR providers disabled or fake so the project can be inspected without committing secrets.

Run database migrations:

```bash
backend/scripts/with_env.sh -- uv --project backend run alembic -c backend/alembic.ini upgrade heads
```

Start backend and web frontend:

```bash
make dev
```

Useful targeted commands:

```bash
make dev-api
make dev-web
make test-py
make lint-py
make typecheck-web
make build-web-production
```

## Backend Environment

`backend/scripts/with_env.sh` loads `backend/.env` by default and exports variables before running the target command. Keep `backend/.env` local only.

Important groups:

- Database: `KEEYA_DATABASE_URL`, or split `KEEYA_DB_HOST`, `KEEYA_DB_PORT`, `KEEYA_DB_NAME`, `KEEYA_DB_USER`, `KEEYA_DB_PASSWORD`
- Main agent: `KEEYA_AGENT_PROVIDER`, `KEEYA_AGENT_MODEL`, `KEEYA_AGENT_MODEL_FAMILY`, `KEEYA_AGENT_API_KEY`, `KEEYA_AGENT_BASE_URL`
- Verifier: `VERIFIER_PROVIDER_MODE`, `KEEYA_VERIFIER_*`
- OCR: `OCR_PROVIDER`, `GEMINI_API_KEY`, `OCR_GEMINI_MODEL`, `KEEYA_BANK_STATEMENT_OCR_PROVIDER`
- Teams: `KEEYA_TEAMS_BOT_ID`, `KEEYA_TEAMS_BOT_APP_PASSWORD`, `KEEYA_PUBLIC_WEB_BASE_URL`

For local development without real external calls, keep `VERIFIER_PROVIDER_MODE=fake`, `KEEYA_AGENT_PROVIDER=disabled`, and OCR providers disabled.

## Frontend

Frontend packages live under `frontend/` and use pnpm workspaces.

```bash
cd frontend
pnpm install
pnpm web:dev
pnpm web:typecheck
pnpm web:build:production
```

The web app reads Vite env files from `frontend/web/.env`, `.env.development`, `.env.sit`, and `.env.production`. Local overrides can use Vite's standard ignored `.env.local` files.

Desktop host URLs are configured in `frontend/desktop/env/desktop.env`. Teams manifest examples are in `frontend/teams-app/env/`; replace placeholder IDs and domains before packaging a real Teams app.

## Verification

```bash
make test-py
make lint-py
make typecheck-web
make build-web-production
make typecheck-teams-app
make test-teams-app
```

The GitHub Actions workflow runs focused backend tests, backend linting, web typecheck, and production web build.

## License

Apache-2.0. See `LICENSE`.
