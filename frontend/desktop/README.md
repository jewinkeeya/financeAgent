# Keeya Desktop Host Shell

This package wraps `frontend/web` in a Tauri 2 desktop shell.

It owns native shell concerns only:

- desktop window configuration
- loading the shared web workspace
- deep links and host permissions in later tasks
- desktop packaging in later tasks

Business pages must stay in `frontend/web`. The `src/` directory keeps TypeScript shell metadata. The `src-tauri/` directory is the required Tauri native host project.

## Development Preview

Install the Rust toolchain first because Tauri builds a native host:

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
source "$HOME/.cargo/env"
rustup --version
cargo --version
```

Then run:

```bash
pnpm desktop:dev
```

`pnpm desktop:dev` is local debugging. The desktop runner passes
`http://localhost:3000` to `tauri dev --config`, probes that URL first, reuses an
existing local Web frontend when it responds, and starts `web:dev` only when the
local server is absent.

Non-local desktop startup modes must use their own Web frontend address:

```bash
pnpm desktop:dev:local         # local debug, default URL http://localhost:3000
pnpm desktop:dev:development   # requires KEEYA_DESKTOP_WEB_URL_DEVELOPMENT
pnpm desktop:dev:sit           # requires KEEYA_DESKTOP_WEB_URL_SIT
pnpm desktop:dev:production    # requires KEEYA_DESKTOP_WEB_URL_PRODUCTION
```

`KEEYA_DESKTOP_WEB_URL` can override the selected mode URL for a one-off run.
`frontend/desktop/src-tauri/tauri.conf.json` intentionally keeps `build.devUrl`
as `null`; package scripts always inject the selected address through Tauri's
`--config` merge option.

The shared configuration file is `frontend/desktop/env/desktop.env`; it declares
all non-local desktop Web URLs in one place:

```bash
KEEYA_DESKTOP_WEB_URL_DEVELOPMENT=https://dev-web.keeya.example
KEEYA_DESKTOP_WEB_URL_SIT=https://sit-web.keeya.example
KEEYA_DESKTOP_WEB_URL_PRODUCTION=https://app.keeya.example
```

For personal overrides that should not be committed, use
`frontend/desktop/env/desktop.local.env` with the same variable names.

## Production Build Note

`pnpm desktop:build` is wired to the production `.app` build, and Tauri's
frontend prebuild step delegates to the desktop Web runner. The runner calls the
same Web build scripts used by the Web package.

```bash
pnpm desktop:build:app:development
pnpm desktop:build:app:sit
pnpm desktop:build:app:production
```

Mode-specific desktop builds also inject the selected Web address into Tauri
`build.frontendDist`, which is the URL the packaged app loads:

```bash
pnpm desktop:build:app:sit
pnpm desktop:build:app:production
```

Those commands read `frontend/desktop/env/desktop.env`. For a one-off override,
set `KEEYA_DESKTOP_WEB_URL` in the current shell before running the command.

The default desktop build outputs a macOS `.app` bundle at:

```bash
frontend/desktop/src-tauri/target/release/bundle/macos/Keeya Finance.app
```

For a distributable DMG, run:

```bash
pnpm desktop:build:dmg
```

Mode-specific DMG builds are also available:

```bash
pnpm desktop:build:dmg:development
pnpm desktop:build:dmg:sit
pnpm desktop:build:dmg:production
```

The simple DMG packager keeps the historical production filename and adds
`_development` or `_sit` before the architecture suffix for non-production DMGs.

The default DMG command first builds the `.app`, then wraps it with a simple `hdiutil create -srcfolder` package. It intentionally avoids Finder AppleScript so it works in Codex, CI, and terminals without Finder automation permission.

For Tauri's decorated DMG window layout, run:

```bash
pnpm desktop:build:dmg:tauri
```

That path invokes Tauri/create-dmg's Finder AppleScript. On macOS automation, CI, or terminals without Finder Apple Events permission, it can fail with `-1743`.

## Windows Installers

Windows installers must be generated on a Windows machine or Windows CI runner.
Use the Windows target scripts when the runner OS is Windows:

```powershell
pnpm desktop:build:windows:development
pnpm desktop:build:windows:sit
pnpm desktop:build:windows:production
```

`desktop:build:windows:*` asks Tauri for both Windows installer formats:

- MSI: `frontend/desktop/src-tauri/target/release/bundle/msi/*.msi`
- NSIS EXE: `frontend/desktop/src-tauri/target/release/bundle/nsis/*.exe`

The Windows scripts use `--mode` instead of `KEY=value command` so the same
package entry works in PowerShell, cmd, and Unix shells.

## Packaging Model

Desktop packaging validates the matching Web build and injects the selected Web
address into Tauri:

- `desktop:build:*:development` runs Web `build:development`.
- `desktop:build:*:sit` runs Web `build:sit`.
- `desktop:build:*:production` runs Web `build:production`.
- The packaged app loads the selected `KEEYA_DESKTOP_WEB_URL_*` address.

The desktop shell remains a host-only package; business pages must stay in `frontend/web`.
