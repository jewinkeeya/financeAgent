# Keeya Teams App Host Shell

This package contains the Microsoft Teams App host shell for Keeya Personal Tab delivery.

It owns:

- Teams App manifest metadata
- Personal App navigation metadata (`Chat=Bot`, `Tasks`, `Settings`)
- host configuration for loading `frontend/web`
- future Teams deep link configuration

## Manifest generation

Use the package-level generator when you need an inspectable manifest snapshot:

```bash
pnpm --dir frontend --filter teams-app manifest:generate
pnpm --dir frontend --filter teams-app manifest:generate:dev
pnpm --dir frontend --filter teams-app manifest:generate:prod
```

Generated snapshots are written under `frontend/teams-app/package/manifest*.json`
with the matching `fr.json` localization file and are ignored by git.
The repository no longer keeps a `manifest/` directory,
because checked-in manifest snapshots looked like a packaging source but were not
read by `package:build`.

## Upload-ready package build

To build a Teams sideload package (`.zip`) that is ready for custom app upload:

```bash
pnpm --dir frontend --filter teams-app package:build:auto
pnpm --dir frontend --filter teams-app package:build
pnpm --dir frontend --filter teams-app package:build:dev
pnpm --dir frontend --filter teams-app package:build:prod
```

By default the builder writes:

- `frontend/teams-app/package/keeya-teams-app.local.zip`
- `frontend/teams-app/package/keeya-teams-app.dev.zip`
- `frontend/teams-app/package/keeya-teams-app.prod.zip`

You can also override the output location:

```bash
pnpm --dir frontend --filter teams-app package:build -- --output /absolute/path/keeya-teams.zip
```

The generated zip is intentionally flat and contains exactly the files Teams custom app
upload expects:

- `manifest.json`
- `fr.json`
- `color.png`
- `outline.png`

Current icon assets live in `frontend/teams-app/assets/`.

The main manifest uses English as the default language and declares French through
`localizationInfo.additionalLanguages`. The checked-in French source lives at
`frontend/teams-app/localization/fr.json`; package generation emits the upload-ready
`fr.json` from the final manifest so localized `staticTabs[n].name` entries stay aligned
when the optional bot chat tab is present.

### Automatic local tunnel sync + package build

If you are testing the local Teams app against `frontend/web` on port `3000`, you can now
use one command to:

1. verify local `http://127.0.0.1:3000/teams/tasks` is reachable
2. create a fresh anonymous dev tunnel
3. create the tunnel port with the correct `auto` protocol
4. host the tunnel in the background
5. write the generated HTTPS URL into:
   - `frontend/teams-app/env/.env.local`
   - `backend/.env`
6. build `frontend/teams-app/package/keeya-teams-app.local.zip`

Use:

```bash
pnpm --dir frontend --filter teams-app package:build:auto
```

The command prints:

- the created dev tunnel id
- the generated public tunnel URL
- the updated env file paths
- the local Teams package zip path

Runtime files are written to:

- `frontend/teams-app/package/devtunnel.local.log`
- `frontend/teams-app/package/devtunnel.local.pid`
- `frontend/teams-app/package/devtunnel.local.tunnel-id`

Rerunning the command will stop the previously tracked host process, delete the previously
tracked tunnel, create a fresh tunnel, and rebuild the package with the new URL.

If you want to stop the current background host manually:

```bash
kill "$(cat frontend/teams-app/package/devtunnel.local.pid)"
```

The CLI now loads config in this precedence order:

1. `frontend/teams-app/env/.env.<mode>`
2. shell environment variables

For local sideloading, copy `frontend/teams-app/env/.env.local.example` to
`frontend/teams-app/env/.env.local` and fill your own tenant values. The local
file is ignored by Git; manifest generation and package build use it when
`--env local` is selected.

Required environment variables:

- `KEEYA_TEAMS_APP_ID`
- `KEEYA_TEAMS_BASE_URL`

Recommended environment variables for the current Keeya Teams Personal App:

- `KEEYA_TEAMS_BOT_ID`
- `KEEYA_TEAMS_APP_NAME`
- `KEEYA_TEAMS_BASE_URL`

Optional environment variables:

- `KEEYA_TEAMS_BOT_ID`
- `KEEYA_TEAMS_APP_NAME`
- `KEEYA_TEAMS_VALID_DOMAINS`
- `KEEYA_TEAMS_PRIVACY_PATH`
- `KEEYA_TEAMS_TERMS_PATH`
- `KEEYA_TEAMS_TASKS_PATH`
- `KEEYA_TEAMS_SETTINGS_PATH`
- `KEEYA_TEAMS_WEBSITE_PATH`

Current public example config:

- `env/.env.local.example`: template for ignored local overrides
- `env/.env.local`: ignored local overrides for your own Teams App ID, Bot ID, and HTTPS tab host
- `env/.env.dev`: placeholder dev web domain plus Teams app/bot ids for your own tenant
- `env/.env.prod`: placeholder production web domain plus Teams app/bot ids for your own tenant

When `KEEYA_TEAMS_BOT_ID` is present, the generated manifest includes a personal-scope bot
and inserts the reserved `conversations` tab before the hosted `Approvals`, `Tasks`, and
`Settings` tabs. When the bot id is absent, the manifest still generates the three hosted
tabs so the Web side can be exercised before the bot runtime is ready.

For Teams SSO, the Entra App Registration must expose an Application ID URI that matches
the generated manifest `webApplicationInfo.resource`. Because this app includes both a
Personal Tab and Bot, the local URI format is:

```text
api://<current-dev-tunnel-host>/botid-<KEEYA_TEAMS_BOT_ID>
```

For a local tunnel this looks like:

```text
api://<generated-tunnel-host>/botid-<your-bot-app-id>
```

It does not own Bot Framework runtime behavior. Teams Bot message handling, Adaptive Card callbacks, proactive notifications, and identity binding remain in `backend/teams-bot`.

Current bot webhook path:

- `backend/api`: `POST /teams/bot/messages`

To make Teams chat replies visible, the backend runtime also needs:

- `backend/.env`: `KEEYA_TEAMS_BOT_ID`
- `backend/.env`: `KEEYA_TEAMS_BOT_APP_PASSWORD`
- `backend/.env`: `KEEYA_PUBLIC_WEB_BASE_URL`

## Local test checklist

Before sideloading the package into Teams:

1. Make sure `KEEYA_TEAMS_BASE_URL` points to an HTTPS address that Teams can open.
2. Run `pnpm --dir frontend --filter teams-app package:build` to produce the zip.
3. In Teams, open `Apps -> Manage your apps -> Upload an app -> Upload a custom app`.
4. Select the generated zip and confirm the app installs with `Chat`, `Approvals`, `Tasks`, and `Settings`.

## Dev tunnel login and host flow

When local `frontend/web` is running on port `3000`, Teams still cannot open it directly.
You need a public HTTPS tunnel that forwards to your local Vite server. The current project
uses Microsoft Dev Tunnels for that bridge.

### 1. Install the CLI

If `devtunnel` is not already on your machine, install the macOS arm64 binary manually:

```bash
curl --http1.1 -L --fail --output /tmp/devtunnel-osx-arm64.zip \
  https://tunnelsassetsprod.blob.core.windows.net/cli/osx-arm64-devtunnel-zip
mkdir -p ~/.local/bin
unzip -o /tmp/devtunnel-osx-arm64.zip -d ~/.local/bin
chmod +x ~/.local/bin/devtunnel
~/.local/bin/devtunnel --version
```

If your shell does not already include `~/.local/bin` in `PATH`, call the binary with the
full path shown above.

### 2. Start local services first

```bash
make dev-api
make dev-web
```

`make dev-web` starts Vite with `0.0.0.0`, so Dev Tunnels can forward requests from the
public HTTPS endpoint back to your local machine.

### Recommended shortcut

Once `devtunnel` login is complete and local services are running, the preferred workflow is:

```bash
make build-teams-package-auto
```

That root command wraps the automatic flow above and gives you an upload-ready local Teams
package in one step.

### 3. Generate the device code

Device codes are generated by the login command itself:

```bash
~/.local/bin/devtunnel user login --use-device-code-auth
```

The CLI prints a message like:

```text
To sign in, use a web browser to open the page https://login.microsoft.com/device
and enter the code NCK8SBL2P to authenticate.
```

That short code is the device code. Open `https://login.microsoft.com/device`, enter the
code, and finish the Microsoft account or Entra ID login flow in your browser.

If the page says the code is invalid or expired, simply rerun the same command to generate
a fresh one. The code is short-lived and cannot be reused after timeout.

You can verify login status with:

```bash
~/.local/bin/devtunnel user show
```

### 4. Host local port `3000` manually

After login succeeds, expose the local Vite server:

```bash
~/.local/bin/devtunnel create -a -j
~/.local/bin/devtunnel port create <tunnel-id> -p 3000 --protocol auto -j
~/.local/bin/devtunnel host <tunnel-id>
```

If you need to stop the tunnel later, use `Ctrl+C` in that terminal.

The host command prints a public tunnel URL. That URL is the one Teams should open, for
example:

```text
https://<generated-tunnel-host>
```

You should then be able to open:

```text
https://<generated-tunnel-host>/teams/tasks
```

### 5. Sync the generated URL back into project config

Once the tunnel is working, update these fields so manifest generation and Teams Bot links
stay aligned with the current public host:

- `frontend/teams-app/env/.env.local`
  - `KEEYA_TEAMS_BASE_URL=https://<generated-tunnel-host>`
  - `KEEYA_TEAMS_VALID_DOMAINS=<generated-tunnel-host-without-protocol>`
- `backend/.env`
  - `KEEYA_PUBLIC_WEB_BASE_URL=https://<generated-tunnel-host>`

After updating those values, rebuild the local Teams package:

```bash
make build-teams-package
```

That produces `frontend/teams-app/package/keeya-teams-app.local.zip` with the current tunnel
host embedded in the manifest.
