---
name: iced-t3
description: Use when configuring T3 Code settings, models, effort or thinking levels, providers, MCP servers, keybindings, themes, chrome CSS, Desktop deferral, or managed policy on machines managed by iced-t3, or when diagnosing settings drift.
---

# iced-t3

Manage T3 Code declaratively through Nix (`programs.t3.*`, or `services.t3.*` on NixOS) instead of editing writable profile files on disk directly.

## Commands

- `iced-t3 settings [FILTER] [--target server|client|desktop|keybindings|themes|chrome|all] [--json]`: Discover every manageable server, client, and desktop setting, keybinding command, built-in and custom theme, and UI chrome hook (`THEME_CSS_HOOKS`, color roles, reach `desktop-only` vs `desktop+web`, `shadowedBy`, ownership, and built-in defaults).
- `iced-t3 check [--json]`: Validate the compiled manifest and live profile health before or after edits, catching silent no-ops, Desktop deferral (`pending-desktop-exit`), shadowed theme backgrounds, and `#58867` sync status.
- `iced-t3 doctor [--json]`: Inspect profile locks, Desktop `SingletonLock` state, SQLite `serverOwnerDb`, commit journals, ledger schema version, background precedence conflicts, and `capabilities.serverClientSettingsSync` (`supported`, `unsupported`, or `unknown`).
- `iced-t3 freeze [--target server|desktop|client|keybindings|themes|all] [--mode default|enforce] [--format nix|json] [--output-dir DIR] [--include-managed]`: Capture live UI edits from disk as scrubbed Nix attrsets. Pass `--target themes --output-dir <dir>` to export custom theme JSON, CSS, and background image assets into Nix-ready files.
- `iced-t3 diff [--json] [--check]`: Compare the compiled manifest against the profile files and ledger on disk without modifying them. `--check` exits `8` when changes, deferrals, or conflicts are pending.
- `iced-t3 adopt (--operation-id <id> ... | --all) [--server-owner-db <path>] [--verbose]`: Apply Nix declarations back onto disk over diverged UI edits. `--all` resets diverged `default` units and never overwrites `seedOnce`. Exits `8` with retry guidance if a selected override is deferred while T3 Desktop is running or blocked by pending recovery.
- `nix run .#t3-bump -- [--repo OWNER/NAME] [--tag TAG] [--output PATH] [--github-token-env VAR] [--check] [--verify-downloads]` (or `nix run --inputs-from . iced-t3#t3-bump -- ...` from a downstream flake): Pin a T3 Code release from GitHub in `releases/upstream.json` or a custom path. Home Manager does not install `t3-bump` on `PATH`.

Global options (`--state-dir`, `--manifest`, `--introspection`, `--facts`, `--secret-rules`, `--reconciler`, `--server-owner-db`) work before or after any `iced-t3` command listed above. The maintenance commands `reconcile`, `oracle`, `bump`, and `bump-ci` take their own flags after the command name (see `iced-t3 <command> --help`). Compatibility wrappers `iced-t3-diff` and `iced-t3-adopt` invoke the same `diff` and `adopt` actions.

Keep `freeze` and `adopt` distinct: `freeze` captures live edits from disk into Nix, while `adopt` overwrites diverged edits on disk with what Nix declares.

## Core rules

1. **Inspect before editing.** Run `iced-t3 settings --target all --json` (or narrow with `--target client`, `--target chrome`, etc.) to confirm exact keys, reach, `shadowedBy`, color roles, and `THEME_CSS_HOOKS` selectors before writing Nix. Run `iced-t3 check` and `iced-t3 doctor --json` before and after switching.
2. **Edit Nix, never live profile JSON.** Declare changes under `programs.t3.*`, `services.t3.*`, or `programs.t3.policy.*`. Never hand-edit `settings.json`, `desktop-settings.json`, `client-settings.json`, `keybindings.json`, or `themes/*`, and never symlink `/nix/store` files over them.
3. **Respect consumer reach and Desktop deferral.**
   - Standalone servers do not consume `client-settings.json` or `desktop-settings.json` until `pingdotgg/t3code#58867` merges (`capabilities.serverClientSettingsSync == "supported"`).
   - Enable `programs.t3.desktop.enable = true` when managing Desktop profiles so `iced-t3` watches `SingletonLock`, defers Desktop writes while T3 Desktop is open (`pendingDesktopExit: true`), and retries via `systemd.user.paths` (Linux) or `launchd` `WatchPaths` (macOS).
   - For settings that must reach both Desktop and Web clients today, use server seeds: `defaultTheme`, `defaultAppearance`, and `defaultSidebarRowLayout`.
4. **Choose the right ownership mode.**
   - `default`: Apply Nix updates while disk matches the last applied form. Preserve user UI edits and resets to built-in defaults across restarts. On dense `client-settings.json`, `clientSettings.migrateDenseDefaults` runs a one-time `reconcile-dense-defaults` migration for pre-v2 profiles.
   - `enforce`: Converge disk to the Nix value on every activation and server restart. Retire the setting according to its `retire` policy when removed from Nix.
   - `seedOnce`: Write once on a fresh profile, never overwrite, and never retire (`retire = "none"`).
5. **Keep plaintext secrets out of Nix.** Nix evaluation enforces one unified secret guard (`data/secret-rules.json`) across all manifest operations, nested `projectSettingsOverrides.*.mcpServers.*`, CLI `args`/`launchArgs`/`server.extraArgs`, percent-encoded URL queries (`?%74oken=`), theme JSON/CSS, `policy.settings`, `policy.supportUrl`, and `server.environment`. Use `{ provider; reference; }` secret references, a runtime path outside `/nix/store` in `environmentFile` (Linux/systemd only), or a runtime credential broker.
6. **Keep `ModelSelection` atomic, `customFrontend` recoverable, and fork features guarded.**
   - Configure model and thinking or effort choices with `programs.t3.models` and `programs.t3.roles` (or `settings.<mode>.*ModelSelection`), never with `settings.leaves`.
   - Set `programs.t3.desktop.customFrontend.directory` (always `default` mode; `desktopSettings.enforce.customFrontend` is rejected so Desktop can recover from a broken bundle). For a server-served Web UI override, wrap the runtime with `iced-t3.lib.withCustomClient`.
   - Guard fork-only features with `runtime.requiredFeatures` or `providers.<id>.fork.{sensitive,selfTextGeneration}`.

## Option and path map

- **Settings:** `programs.t3.settings.{default,enforce,seedOnce,leaves,setMembers}` (`settings.json`), `desktopSettings.{default,enforce,seedOnce,leaves}` (`desktop-settings.json`), `clientSettings.{default,enforce,seedOnce,leaves,migrateDenseDefaults}` (`client-settings.json`), and `keybindings.{default,enforce,retire}` (`keybindings.json`).
- **Desktop and server seeds:** `programs.t3.desktop.{enable,allowUnknownClientKeys,customFrontend.directory}`, `allowServerOnlyClientSettings`, `defaultTheme`, `defaultThemeMode`, `defaultAppearance`, `defaultAppearanceMode`, `defaultSidebarRowLayout`, and `defaultSidebarRowLayoutMode`.
- **Providers and MCP:** `programs.t3.providers.<id>`, `providerModelPreferencesMode`, and `mcpServers.<name>`.
- **Models and roles:** `programs.t3.models.<name>` (`t3`, plus optional `claude`, `codex`, and `agy`), `roles.<slot>` (`default`, `textGeneration`, `fallback`, `reviewGuide`, `sourceControlWriter`, `speechPostProcessing`), `rolesMode`, and read-only `resolvedRoles`.
- **Themes and migrations:** `programs.t3.themes.<id>.{source,settings,css,cssFile,background,mode,retire}` (copied as regular files to `<stateDir>/themes/<id>.json` and `<id>.<ext>` with precedence `webp > png > jpg > jpeg`, max 16 MiB background, max 100k local-only CSS), and `migrations`.
- **Server and policy:** `programs.t3.server.*` (including `serverOwnerDb` passed to both activation and `exec`), `services.t3.*` (NixOS system service), and `policy.*` (`/etc/t3code/policy.json` on NixOS, `/Library/Application Support/T3Code/policy.json` on nix-darwin).

## Common workflows

### Change a setting, role, or server seed

1. Run `iced-t3 settings --target all --json` (or `iced-t3 settings <filter>`) to verify exact keys, reach, `shadowedBy`, and defaults.
2. Edit `programs.t3.*` in Nix.
3. Validate against the pinned runtime with `nix flake check` (when the flake exports a T3 check such as `checks.<system>.t3`) or build the activation package / `compiledManifest`.
4. Rebuild and switch, then run `iced-t3 check` and `iced-t3 doctor --json` to confirm no silent no-ops or stuck Desktop deferrals.

### Iterate on theme CSS and backgrounds

1. Inspect cataloged hooks and color roles with `iced-t3 settings --target chrome --json` and `iced-t3 settings --target themes --json`.
2. Target only cataloged `THEME_CSS_HOOKS` selectors and keep CSS strictly local (no `@import`, `image-set()`, or remote `url()`).
3. Declare `programs.t3.themes.<id>` with `source` or `settings`, optional `css` or `cssFile`, and optional `background` (`.webp`, `.png`, `.jpg`, or `.jpeg`), plus `defaultTheme = "<id>"` and `defaultAppearance = "dark" | "light" | "system"`.
4. To capture an existing theme built in the T3 theme editor into Nix, run `iced-t3 freeze --target themes --output-dir ./themes` and reference the exported files from `programs.t3.themes.<id>`.
5. Run `iced-t3 doctor --json` after switching to confirm no unowned higher-precedence background file shadows the managed asset.

### Reconcile drift after UI edits

1. Run `iced-t3 diff` (or `iced-t3 diff --check` in scripts) and `iced-t3 doctor --json`.
2. If Desktop deferral reports `pendingDesktopExit: true`, quit T3 Desktop so the watcher applies deferred files cleanly.
3. To keep UI edits in Nix, run `iced-t3 freeze` (or `iced-t3 freeze --target themes --output-dir <dir>`), paste the output into `programs.t3.*`, validate, and switch.
4. To discard UI edits and restore Nix declarations, run `iced-t3 adopt --operation-id <id>` or `iced-t3 adopt --all`.

### Upgrade T3 Code

1. Inside the `iced-t3` repository, run `nix run .#t3-bump -- --verify-downloads`, regenerate the upstream catalog with `just extract-catalog`, rebuild example manifests with `just regenerate-examples`, and run `nix flake check`.
2. In a downstream flake pinning a fork release, run `nix run --inputs-from . iced-t3#t3-bump -- --repo OWNER/NAME --tag TAG --output releases/fork.json`, then validate with `nix flake check` or build `compiledManifest`.
3. Update any renamed or removed keys reported with their `programs.t3.*` option path.
