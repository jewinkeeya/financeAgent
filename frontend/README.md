# Keeya Frontend Workspace

This directory is the pnpm workspace for all Keeya frontend delivery surfaces.
All commands below should be run from `frontend/` unless a command explicitly says
to run from the repository root.

## Workspace Layout

| Package | Purpose | Runtime |
| --- | --- | --- |
| `web` | Shared Vite + React application used by browser, desktop, and Teams tab surfaces. | Browser CSR static assets |
| `desktop` | Tauri 2 host shell for the shared Web application. | Native desktop shell loading `web` |
| `teams-app` | Microsoft Teams App manifest, icons, localization, and sideload package builder. | Teams Personal App host metadata |
| `ui` | Shared shadcn-style UI primitives exported as `@keeya/ui`. | Library only |
| `contracts` | Shared frontend contracts exported as `@keeya/contracts`. | Library only |

Business screens belong in `frontend/web`. The Desktop and Teams packages should
only own host configuration, packaging, and platform integration metadata.

## Prerequisites

- Node.js compatible with the workspace dependencies.
- pnpm `10.28.1` or newer compatible with the lockfile.
- Rust toolchain for Desktop/Tauri work.
- Microsoft Dev Tunnels CLI for local Teams sideload testing.
- Backend API running locally or reachable from the configured frontend API URL.

Install frontend dependencies:

```bash
cd frontend
pnpm install
```

From the repository root, the equivalent install target is:

```bash
make install-web
```

## Shared Commands

```bash
# Web
pnpm web:dev
pnpm web:dev:sit
pnpm web:build:development
pnpm web:build:sit
pnpm web:build:production
pnpm web:preview:production
pnpm web:typecheck
pnpm web:test

# Desktop
pnpm desktop:dev
pnpm desktop:dev:local
pnpm desktop:dev:development
pnpm desktop:dev:sit
pnpm desktop:dev:production
pnpm desktop:build:app
pnpm desktop:build:app:development
pnpm desktop:build:app:sit
pnpm desktop:build:app:production
pnpm desktop:build:dmg
pnpm desktop:build:dmg:development
pnpm desktop:build:dmg:sit
pnpm desktop:build:dmg:production
pnpm desktop:build:dmg:tauri
pnpm desktop:build:windows
pnpm desktop:build:windows:development
pnpm desktop:build:windows:sit
pnpm desktop:build:windows:production
pnpm desktop:test
pnpm desktop:typecheck

# Teams App
pnpm --filter teams-app manifest:generate
pnpm --filter teams-app manifest:generate:dev
pnpm --filter teams-app manifest:generate:prod
pnpm --filter teams-app package:build:auto
pnpm --filter teams-app package:build
pnpm --filter teams-app package:build:dev
pnpm --filter teams-app package:build:prod
pnpm --filter teams-app typecheck
pnpm --filter teams-app test
```

Repository-root shortcuts are also available through `make`, including
`make dev`, `make dev-web`, `make dev-web-sit`, `make dev-desktop`,
`make build-web-production`, `make build-desktop-dmg`, `make build-desktop-windows`,
`make build-teams-package-auto`, and `make build-teams-package-prod`.

## Web Application

### Configuration

The Web package is a Vite static application. Vite modes map to these files:

| Mode | Primary config file |
| --- | --- |
| `development` | `frontend/web/.env.development` |
| `sit` | `frontend/web/.env.sit` |
| `production` | `frontend/web/.env.production` |

Shared defaults can live in `frontend/web/.env`. Local overrides can use Vite's
standard `.env.local` and `.env.<mode>.local` files.

The Web app must have one API routing strategy:

| Variable | Required when | Notes |
| --- | --- | --- |
| `VITE_KEEYA_API_GATEWAY_PREFIX` | Using same-origin API gateway/proxy routing. | Example shape: `/finance-api`. Vite rewrites this prefix to the backend during local dev. |
| `VITE_KEEYA_API_PROXY_TARGET` | Local dev with `VITE_KEEYA_API_GATEWAY_PREFIX`. | Defaults to `http://127.0.0.1:8000` when omitted. |
| `VITE_KEEYA_API_BASE_URL` | Using a direct backend base URL instead of same-origin gateway routing. | Do not set this and the gateway prefix to conflicting targets. |

If neither `VITE_KEEYA_API_BASE_URL` nor `VITE_KEEYA_API_GATEWAY_PREFIX` is set,
the Vite config fails fast because the frontend cannot safely route API calls.

### Start

Start only the Web frontend:

```bash
cd frontend
pnpm web:dev
```

Start Web in SIT mode:

```bash
cd frontend
pnpm web:dev:sit
```

Start backend and Web together from the repository root:

```bash
make dev
```

The Web dev server binds to `0.0.0.0` so it can be reached by local host shells
and tunnels. Vite uses its default port unless another command supplies one.

### Build And Preview

```bash
cd frontend
pnpm web:build:development
pnpm web:build:sit
pnpm web:build:production
pnpm web:preview:production
```

Build output is written to:

```text
frontend/web/dist
```

### Deploy

Deploy `frontend/web/dist` to a static hosting target such as Nginx, object
storage plus CDN, or another static web host. The app is React Router CSR, so
the host must fall back all application routes to `index.html`.

For production same-origin routing, configure the web host or gateway so
`VITE_KEEYA_API_GATEWAY_PREFIX` forwards to the backend API. For direct API
routing, set `VITE_KEEYA_API_BASE_URL` at build time and ensure CORS, cookies,
and credentials match the backend deployment.

When the same Web build is loaded inside Teams, the production host must allow
Teams and Microsoft 365 frame ancestors for the Teams tab paths.

## Desktop Application

### Configuration

The Desktop package is a Tauri 2 shell. Its main host configuration is:

```text
frontend/desktop/src-tauri/tauri.conf.json
```

Important defaults:

- `build.devUrl` in `tauri.conf.json`: `null`; desktop scripts inject the selected URL with `tauri dev --config`
- Development pre-start command: `pnpm --filter desktop exec node scripts/desktop-web-runner.mjs dev`
- Packaging pre-build command: `pnpm --filter desktop exec node scripts/desktop-web-runner.mjs build`
- Bundled frontend directory: `frontend/web/dist`
- Product name: `Keeya Finance`
- Bundle identifier: `com.keeya.finance`

Install Rust before running or packaging Desktop:

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
source "$HOME/.cargo/env"
rustup --version
cargo --version
```

### Start

```bash
cd frontend
pnpm desktop:dev
```

`pnpm desktop:dev` is local debugging. The desktop runner passes
`http://localhost:3000` to `tauri dev --config`, probes that URL first, reuses an
existing local Web frontend when it responds, and starts `web:dev` only when the
local server is absent.

Non-local desktop modes must point at their own deployed Web frontend address:

```bash
pnpm desktop:dev:local         # local debug, default URL http://localhost:3000
pnpm desktop:dev:development   # requires KEEYA_DESKTOP_WEB_URL_DEVELOPMENT
pnpm desktop:dev:sit           # requires KEEYA_DESKTOP_WEB_URL_SIT
pnpm desktop:dev:production    # requires KEEYA_DESKTOP_WEB_URL_PRODUCTION
```

For one-off checks, `KEEYA_DESKTOP_WEB_URL` overrides the selected mode URL.
The shared desktop address configuration lives in
`frontend/desktop/env/desktop.env`; personal overrides can live in
`frontend/desktop/env/desktop.local.env`.

Repository-root shortcut:

```bash
make dev-desktop
```

### Build And Package

Build the macOS `.app` bundle:

```bash
cd frontend
pnpm desktop:build:app
```

Mode-specific `.app` builds mirror the Web build scripts:

```bash
pnpm desktop:build:app:development
pnpm desktop:build:app:sit
pnpm desktop:build:app:production
```

For mode-specific packages, the same URL variables are injected into Tauri
`build.frontendDist`, which controls the Web address loaded by the packaged app:

```bash
pnpm desktop:build:app:sit
pnpm desktop:build:app:production
```

The selected address is read from `frontend/desktop/env/desktop.env`. For a
one-off override, set `KEEYA_DESKTOP_WEB_URL` in the current shell before
running the command.

Output:

```text
frontend/desktop/src-tauri/target/release/bundle/macos/Keeya Finance.app
```

Build a simple distributable DMG:

```bash
cd frontend
pnpm desktop:build:dmg
```

Mode-specific DMG builds are available with the same environment mapping:

```bash
pnpm desktop:build:dmg:development
pnpm desktop:build:dmg:sit
pnpm desktop:build:dmg:production
```

The simple DMG packager keeps the production filename unchanged and adds
`_development` or `_sit` for non-production DMGs.

Build Tauri's decorated DMG:

```bash
cd frontend
pnpm desktop:build:dmg:tauri
```

The decorated Tauri DMG path may require Finder Apple Events permission on
macOS. The project default `desktop:build:dmg` uses a simpler `hdiutil` flow.

Build Windows installers on a Windows machine or Windows CI runner:

```powershell
cd frontend
pnpm desktop:build:windows:production
```

Mode-specific Windows builds are also available:

```powershell
pnpm desktop:build:windows:development
pnpm desktop:build:windows:sit
pnpm desktop:build:windows:production
```

The Windows command requests both installer targets from Tauri:

```text
frontend/desktop/src-tauri/target/release/bundle/msi/*.msi
frontend/desktop/src-tauri/target/release/bundle/nsis/*.exe
```

DMG is a macOS disk image and is not a Windows installer. MSI and NSIS EXE are
Windows installer formats and should be produced on Windows.

### Deploy

For internal testing, distribute the generated DMG, MSI, or EXE through the
team's approved file distribution channel. For external macOS distribution, sign
and notarize the application with the appropriate Apple Developer credentials
before publishing the DMG.

Desktop packaging validates the selected Web build and injects the selected
`KEEYA_DESKTOP_WEB_URL_*` address. Configure the environment address before
packaging so the installed app opens the intended Web frontend.

## Microsoft Teams App

### Configuration

The Teams package owns manifest generation and sideload package creation. It
does not own Bot Framework runtime behavior; bot message handling lives in
`backend/teams-bot` and the backend API.

Environment files:

| Environment | File | Use case |
| --- | --- | --- |
| `local` | `frontend/teams-app/env/.env.local` | Local sideloading through a dev tunnel. |
| `dev` | `frontend/teams-app/env/.env.dev` | Shared development or integration tenant. |
| `prod` | `frontend/teams-app/env/.env.prod` | Production Teams app package. |

Required variables:

| Variable | Purpose |
| --- | --- |
| `KEEYA_TEAMS_APP_ID` | Teams app ID used in the generated manifest. |
| `KEEYA_TEAMS_BASE_URL` | Public HTTPS base URL that hosts the Web app for Teams tabs. |

Commonly configured variables:

| Variable | Purpose |
| --- | --- |
| `KEEYA_TEAMS_BOT_ID` | Enables the personal-scope bot and Chat tab in the manifest. |
| `KEEYA_TEAMS_SSO_APP_ID` | Entra app/client ID for Teams SSO. |
| `KEEYA_TEAMS_VALID_DOMAINS` | Comma-separated extra valid domains for the manifest. |
| `KEEYA_TEAMS_APP_NAME` | Display name in Teams. |
| `KEEYA_TEAMS_APPROVALS_PATH` | Hosted path for Approvals. |
| `KEEYA_TEAMS_TASKS_PATH` | Hosted path for Tasks. |
| `KEEYA_TEAMS_SETTINGS_PATH` | Hosted path for Settings. |
| `KEEYA_TEAMS_PRIVACY_PATH` | Privacy policy path. |
| `KEEYA_TEAMS_TERMS_PATH` | Terms of use path. |
| `KEEYA_TEAMS_WEBSITE_PATH` | Website path. |

The manifest builder loads `frontend/teams-app/env/.env.<mode>` first and then
shell environment variables. The default mode is `local`; explicit scripts are
available for `dev` and `prod`.

### Teams Configuration In The Microsoft UI

The env files are the repository representation of what operators configure in
Microsoft UI surfaces. For each target environment, fill the matching
`frontend/teams-app/env/.env.<mode>` file first, build a package, and then use
the UI checklist below to review or publish it.

![Teams UI configuration screenshot map](teams-app/docs/screenshots/teams-ui-configuration-map.svg)

The image above is an illustrative screenshot map that is safe to commit. If you
need real tenant screenshots, capture redacted screenshots with the file names
below and keep secrets, tenant-only IDs, and production URLs out of the image.

| Screenshot file | Capture this UI |
| --- | --- |
| `teams-developer-portal-basic-information.png` | Teams Developer Portal `Basic information`. |
| `teams-developer-portal-branding.png` | Teams Developer Portal `Branding`. |
| `teams-developer-portal-personal-app.png` | Teams Developer Portal `App features -> Personal app`. |
| `teams-developer-portal-bot.png` | Teams Developer Portal `App features -> Bot`. |
| `teams-developer-portal-sso.png` | Teams Developer Portal `Single sign-on`. |
| `teams-developer-portal-domains.png` | Teams Developer Portal `Domain` or `Domains and permissions`. |
| `teams-client-upload-custom-app.png` | Microsoft Teams `Apps -> Manage your apps -> Upload an app -> Upload a custom app`. |
| `teams-admin-center-manage-apps.png` | Teams admin center `Teams apps -> Manage apps`. |
| `entra-expose-api.png` | Microsoft Entra `App registrations -> Expose an API`. |
| `bot-messaging-endpoint.png` | Bot registration `Configuration -> Messaging endpoint`. |

Store real screenshots under `frontend/teams-app/docs/screenshots/` and replace
the illustrative image link above only after the screenshots have been reviewed
for secrets.

#### Setup Order From Scratch

Use this order when creating a new Teams environment. Do not start in the Teams
client upload screen; the upload zip is the last step, after Azure, Entra, and
Developer Portal values agree.

1. Decide the environment:
   - `local`: dev tunnel URL, `frontend/teams-app/env/.env.local`.
   - `dev`: shared development URL, `frontend/teams-app/env/.env.dev`.
   - `prod`: production URL, `frontend/teams-app/env/.env.prod`.

2. Decide the public hosts:
   - Web/Teams tab host: `https://<web-public-host>`.
   - Backend bot webhook host: `https://<backend-public-host>`.
   - Local can use the same dev tunnel host for both if Vite proxies
     `/teams/bot/messages` to the backend.

3. Create the Entra app registration and Azure Bot identity.

4. Create or import the Teams app in Teams Developer Portal.

5. Fill frontend and backend env files.

6. Generate the Teams package zip.

7. Upload or publish the package in Teams.

#### 1. Create The Entra App Registration

Use one app registration for the current Keeya Teams Personal App + Bot setup.
This keeps `KEEYA_TEAMS_BOT_ID` and `KEEYA_TEAMS_SSO_APP_ID` aligned.

1. Open [Azure portal](https://portal.azure.com/).
2. Go to `Microsoft Entra ID`.
3. Go to `App registrations`.
4. Choose `New registration`.
5. Fill:
   - `Name`: `keeya-teams-<local|dev|prod>`.
   - `Supported account types`: use single tenant unless the target tenant
     explicitly needs multi-tenant distribution.
   - `Redirect URI`: leave empty for the initial app registration.
6. Choose `Register`.
7. Copy `Application (client) ID`.

Put that client ID in:

```bash
# frontend/teams-app/env/.env.<mode>
export KEEYA_TEAMS_BOT_ID="<Application client ID>"
export KEEYA_TEAMS_SSO_APP_ID="<Application client ID>"

# backend/.env for local, or backend runtime secrets for dev/prod
export KEEYA_TEAMS_BOT_ID="<Application client ID>"
export KEEYA_TEAMS_SSO_APP_ID="<Application client ID>"
```

Then create the bot secret:

1. In the same app registration, open `Certificates & secrets`.
2. Choose `New client secret`.
3. Copy the secret `Value` immediately. Azure only shows it once.
4. Store it in backend runtime config:

```bash
export KEEYA_TEAMS_BOT_APP_PASSWORD="<client secret value>"
```

Do not put real client secrets in committed frontend env files.

#### 2. Configure Entra SSO

The Teams manifest generated by this repo writes `webApplicationInfo` when
`KEEYA_TEAMS_SSO_APP_ID` is present. The Entra `Application ID URI` must match
the manifest `webApplicationInfo.resource`.

1. In Azure portal, open `Microsoft Entra ID -> App registrations`.
2. Open the app registration created above.
3. Open `Expose an API`.
4. Choose `Add` next to `Application ID URI`.
5. Enter the URI for the current environment:

   ```text
   api://<web-public-host>/botid-<KEEYA_TEAMS_BOT_ID>
   ```

   Example shape:

   ```text
   api://abc123-3000.usw3.devtunnels.ms/botid-00000000-0000-0000-0000-000000000000
   ```

   If the manifest has no bot, the non-bot shape is:

   ```text
   api://<web-public-host>/<KEEYA_TEAMS_SSO_APP_ID>
   ```

6. Add a scope if the portal asks for one:
   - `Scope name`: `access_as_user`.
   - `Who can consent`: follow tenant policy; internal dev usually uses admins
     and users.
   - `Admin consent display name`: `Access Keeya Finance as the signed-in user`.
   - `State`: `Enabled`.
7. In `Authorized client applications`, add the Teams clients that should be
   allowed to request this scope:
   - Teams desktop/mobile: `1fec8e78-bce4-4aaf-ab1b-5451cc387264`.
   - Teams web: `5e3ce6c0-2b1f-4285-8d4b-75ee78787346`.
   - Select the `access_as_user` scope for each client.

For local dev tunnels, the host changes whenever a fresh tunnel is created. When
that happens, regenerate the package and update the Entra `Application ID URI`
to the new generated manifest resource.

#### 3. Create The Azure Bot

1. Open [Azure portal](https://portal.azure.com/).
2. Choose `Create a resource`.
3. Search for `Azure Bot`.
4. Create a bot resource for the same environment:
   - `Bot handle`: `keeya-teams-<local|dev|prod>`.
   - `Subscription` and `Resource group`: choose the target environment.
   - `Pricing tier`: choose the tier approved for the environment.
   - `Microsoft App ID`: use the existing app registration from step 1 when the
     portal offers that option. If the portal creates a new app ID, copy that ID
     back into `KEEYA_TEAMS_BOT_ID` and `KEEYA_TEAMS_SSO_APP_ID` so all values
     still match.
5. After the bot is created, open the bot resource.
6. Open `Configuration`.
7. Set `Messaging endpoint`:

   ```text
   https://<backend-public-host>/teams/bot/messages
   ```

8. Open `Channels`.
9. Add or enable `Microsoft Teams`.
10. Save the channel configuration.

The bot endpoint is backend-owned. The Teams App package only tells Teams which
bot ID belongs to the app; it does not handle bot messages by itself.

#### 4. Create The Teams App In Developer Portal

Open [Teams Developer Portal](https://dev.teams.microsoft.com/apps), then go to
`Apps`.

For a new environment:

1. Choose `New app`.
2. In `Basic information`, copy the generated app ID.
3. Put it in:

   ```bash
   # frontend/teams-app/env/.env.<mode>
   export KEEYA_TEAMS_APP_ID="<Teams Developer Portal app ID>"

   # backend/.env for local, or backend runtime config for dev/prod
   export KEEYA_TEAMS_APP_ID="<Teams Developer Portal app ID>"
   ```

4. Fill `App name`, descriptions, developer name, privacy URL, and terms URL.
5. In `Branding`, upload:
   - `frontend/teams-app/assets/color.png`.
   - `frontend/teams-app/assets/outline.png`.
   - Accent color from `KEEYA_TEAMS_ACCENT_COLOR`.
6. In `App features -> Personal app`, add or verify hosted tabs:
   - `Approvals`: `KEEYA_TEAMS_BASE_URL + KEEYA_TEAMS_APPROVALS_PATH`.
   - `Tasks`: `KEEYA_TEAMS_BASE_URL + KEEYA_TEAMS_TASKS_PATH`.
   - `Settings`: `KEEYA_TEAMS_BASE_URL + KEEYA_TEAMS_SETTINGS_PATH`.
7. In `App features -> Bot`, add the bot from step 3:
   - Bot ID: `KEEYA_TEAMS_BOT_ID`.
   - Scope: `personal`.
   - File support: enabled for this project.
8. In `Single sign-on`, verify:
   - Application/client ID: `KEEYA_TEAMS_SSO_APP_ID`.
   - Resource URI: the same `api://...` value from Entra `Expose an API`.
9. In `Domain` or `Domains and permissions`, add the web host without protocol:

   ```text
   <web-public-host>
   ```

Prefer regenerating and importing the package zip instead of hand-editing every
field in Developer Portal. The package builder is the source-controlled path;
Developer Portal is best used for inspection, validation, and tenant publishing.

#### 5. Fill Env Files

Minimum frontend env for the selected mode:

```bash
export KEEYA_TEAMS_APP_ID="<Teams Developer Portal app ID>"
export KEEYA_TEAMS_BOT_ID="<Azure Bot / Entra application client ID>"
export KEEYA_TEAMS_SSO_APP_ID="<same as KEEYA_TEAMS_BOT_ID for current setup>"
export KEEYA_TEAMS_BASE_URL="https://<web-public-host>"
export KEEYA_TEAMS_VALID_DOMAINS="<web-public-host>"
export KEEYA_TEAMS_APP_NAME="Keeya Finance"
export KEEYA_TEAMS_APPROVALS_PATH="/teams/approvals"
export KEEYA_TEAMS_TASKS_PATH="/teams/tasks"
export KEEYA_TEAMS_SETTINGS_PATH="/teams/settings"
export KEEYA_TEAMS_WEBSITE_PATH="/teams/approvals"
export KEEYA_TEAMS_PRIVACY_PATH="/privacy"
export KEEYA_TEAMS_TERMS_PATH="/terms"
```

Minimum backend runtime env:

```bash
export KEEYA_PUBLIC_WEB_BASE_URL="https://<web-public-host>"
export KEEYA_TEAMS_APP_ID="<Teams Developer Portal app ID>"
export KEEYA_TEAMS_BOT_ID="<Azure Bot / Entra application client ID>"
export KEEYA_TEAMS_SSO_APP_ID="<same as KEEYA_TEAMS_BOT_ID for current setup>"
export KEEYA_TEAMS_BOT_APP_PASSWORD="<client secret value>"
```

Optional backend env:

```bash
export KEEYA_TEAMS_BOT_TENANT_ID="<tenant ID>"
export KEEYA_TEAMS_ATTACHMENT_ALLOWED_HOSTS="<comma-separated-hostnames>"
```

#### 6. Generate And Inspect The Package

Generate a manifest snapshot first when you want to inspect values before
uploading:

```bash
cd frontend
pnpm --filter teams-app manifest:generate
pnpm --filter teams-app manifest:generate:dev
pnpm --filter teams-app manifest:generate:prod
```

Inspect `frontend/teams-app/package/manifest*.json` and confirm:

- `id` equals `KEEYA_TEAMS_APP_ID`.
- `bots[0].botId` equals `KEEYA_TEAMS_BOT_ID` when bot is enabled.
- `webApplicationInfo.id` equals `KEEYA_TEAMS_SSO_APP_ID`.
- `webApplicationInfo.resource` equals the Entra `Application ID URI`.
- `validDomains` contains the web host without protocol.
- Static tab URLs point to the expected `KEEYA_TEAMS_BASE_URL`.

Build the upload zip:

```bash
cd frontend
pnpm --filter teams-app package:build
pnpm --filter teams-app package:build:dev
pnpm --filter teams-app package:build:prod
```

#### 7. Upload Or Publish In Teams

For local or tenant sideload testing:

1. Open Microsoft Teams.
2. Go to `Apps`.
3. Open `Manage your apps`.
4. Choose `Upload an app`.
5. Choose `Upload a custom app`.
6. Select one generated zip, for example
   `frontend/teams-app/package/keeya-teams-app.local.zip`.
7. Install the app.
8. Verify the `Chat`, `Approvals`, `Tasks`, and `Settings` entries.

For shared tenant distribution:

1. Open Teams admin center.
2. Go to `Teams apps`.
3. Use `Manage apps` to upload or review the custom app package.
4. Use app permission policies and app setup policies to control who can install
   or pin the app.

Use the `dev` or `prod` package for Teams admin center publishing. Do not publish
a local dev tunnel package to a shared tenant.

### Start Local Teams Testing

Start the backend from the repository root:

```bash
make dev-api
```

Start the Web app on the port expected by the local Teams auto tunnel flow:

```bash
cd frontend
pnpm --filter web dev --port 3000
```

Teams requires a public HTTPS URL. The recommended local flow is:

```bash
make build-teams-package-auto
```

That command verifies the local Web app on port `3000`, creates a Microsoft Dev
Tunnel, writes the generated URL back into `frontend/teams-app/env/.env.local`
and `backend/.env`, then builds:

```text
frontend/teams-app/package/keeya-teams-app.local.zip
```

If your Web dev server is intentionally running on a different port, pass that
port explicitly:

```bash
cd frontend
pnpm --filter teams-app package:build:auto -- --port 5173
```

Upload the zip in Teams through:

```text
Apps -> Manage your apps -> Upload an app -> Upload a custom app
```

### Generate Manifest Snapshots

```bash
cd frontend
pnpm --filter teams-app manifest:generate
pnpm --filter teams-app manifest:generate:dev
pnpm --filter teams-app manifest:generate:prod
```

Generated manifest snapshots are written under:

```text
frontend/teams-app/package/manifest*.json
```

### Build Teams Packages

```bash
cd frontend
pnpm --filter teams-app package:build
pnpm --filter teams-app package:build:dev
pnpm --filter teams-app package:build:prod
```

Outputs:

```text
frontend/teams-app/package/keeya-teams-app.local.zip
frontend/teams-app/package/keeya-teams-app.dev.zip
frontend/teams-app/package/keeya-teams-app.prod.zip
```

Each zip is flat and contains the files Teams custom app upload expects:

```text
manifest.json
fr.json
color.png
outline.png
```

### Deploy

Deploy the Web static build to the public HTTPS `KEEYA_TEAMS_BASE_URL` used by
the target Teams package. The hosted paths in the manifest must resolve to the
Web routes, for example Approvals, Tasks, and Settings.

Before publishing or uploading the package:

- Confirm `KEEYA_TEAMS_VALID_DOMAINS` includes the public host without protocol.
- Confirm the backend bot endpoint is reachable at `POST /teams/bot/messages`
  when `KEEYA_TEAMS_BOT_ID` is configured.
- Confirm `backend/.env` has the matching Teams bot and public Web settings.
- Confirm the Entra Application ID URI matches the generated manifest
  `webApplicationInfo.resource` when SSO is enabled.
- Build the package for the target mode and upload it through Teams admin center
  or the approved custom app sideload flow.

Microsoft UI references:

- [Developer Portal for Teams](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/build-and-test/teams-developer-portal)
- [Manage apps in Developer Portal](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/build-and-test/manage-your-apps-in-developer-portal)
- [Register an app in Microsoft Entra ID for Teams tab SSO](https://learn.microsoft.com/en-us/microsoftteams/platform/tabs/how-to/authentication/tab-sso-register-aad)
- [Create an Azure Bot resource](https://learn.microsoft.com/en-us/azure/bot-service/bot-service-quickstart-registration?view=azure-bot-service-4.0)
- [Connect a bot to Microsoft Teams](https://learn.microsoft.com/en-us/azure/bot-service/channel-connect-teams?view=azure-bot-service-4.0)
- [Upload your custom app in Teams](https://learn.microsoft.com/en-us/microsoftteams/platform/concepts/deploy-and-publish/apps-upload)
- [Create and host a dev tunnel](https://learn.microsoft.com/en-us/azure/developer/dev-tunnels/get-started)

## Shared UI And Contracts

`frontend/ui` and `frontend/contracts` are workspace libraries. They do not have
standalone start, build, or deploy steps. They are consumed by `frontend/web` and
therefore ship through the Web, Desktop, and Teams deliverables.

When changing these packages, validate at least the downstream Web typecheck and
the relevant host package:

```bash
cd frontend
pnpm web:typecheck
pnpm desktop:typecheck
pnpm --filter teams-app typecheck
```

## Verification Checklist

Use the smallest checklist that matches the change:

```bash
cd frontend
pnpm web:typecheck
pnpm web:test
pnpm --filter teams-app typecheck
pnpm --filter teams-app test
pnpm desktop:typecheck
```

For production packaging checks:

```bash
cd frontend
pnpm web:build:production
pnpm desktop:build:app
pnpm --filter teams-app package:build:prod
```

See also:

- `frontend/web/README.md`
- `frontend/desktop/README.md`
- `frontend/teams-app/README.md`
