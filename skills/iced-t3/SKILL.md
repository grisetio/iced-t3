---
name: iced-t3
description: Use when configuring T3 Code settings, models, effort or thinking levels, providers, MCP servers, keybindings, themes, or managed policy on machines managed by iced-t3, or when diagnosing settings drift.
---

# iced-t3

Manage T3 Code declaratively through Nix (`programs.t3.*`, or `services.t3.*` on NixOS) instead of editing profile files on disk directly.

## Commands

- `iced-t3 settings [FILTER] [--json]`: List manageable T3 server settings with their Nix ownership (`enforce`, `default`, `seedOnce`, `mixed`, or `unmanaged`) and built-in defaults.
- `iced-t3 freeze [--target server|desktop|client|keybindings|all] [--mode default|enforce] [--format nix|json] [--include-managed]`: Capture live UI edits from disk as scrubbed Nix attrsets ready to paste.
- `iced-t3 diff [--json]`: Compare the compiled manifest against the profile files and ledger on disk without modifying them.
- `iced-t3 adopt (--operation-id <id> ... | --all) [--server-owner-db <path>] [--verbose]`: Apply Nix declarations back onto disk over diverged UI edits. `--all` resets diverged `default` units and never overwrites `seedOnce`.
- `nix run .#t3-bump -- [--repo OWNER/NAME] [--tag TAG] [--output PATH] [--github-token-env VAR] [--check] [--verify-downloads]` (or `nix run --inputs-from . iced-t3#t3-bump -- ...` from a downstream flake): Pin a T3 Code release from GitHub in `releases/upstream.json` or a custom path. Home Manager does not install `t3-bump` on `PATH`.

Global options (`--state-dir`, `--manifest`, `--introspection`, `--reconciler`) work before or after any `iced-t3` subcommand. Compatibility wrappers `iced-t3-diff` and `iced-t3-adopt` invoke the same `diff` and `adopt` actions.

Keep `freeze` and `adopt` distinct: `freeze` captures live edits from disk into Nix, while `adopt` overwrites diverged edits on disk with what Nix declares.

## Core rules

1. **Edit Nix, never live profile JSON.** Declare changes under `programs.t3.*`, `services.t3.*`, or `programs.t3.policy.*`. Never hand-edit `settings.json`, `desktop-settings.json`, `client-settings.json`, or `keybindings.json`, and never symlink `/nix/store` files over them.
2. **Choose the right ownership mode.**
   - `default`: Apply Nix updates while disk matches the last applied form. Preserve UI edits by the user and UI resets back to built-in defaults across restarts.
   - `enforce`: Converge disk to the Nix value on every activation and server restart. Retire the setting according to its `retire` policy when you remove it from Nix (`retire = "none"` keeps it on disk).
   - `seedOnce`: Write once on a fresh profile, never overwrite, and never retire (`retire = "none"`).
3. **Keep plaintext secrets out of Nix.** Never put API keys, bearer tokens, `T3CODE_AUTH_TOKEN`, or `user:password@` URLs in manifests, policy settings, or `server.environment`. Use `{ provider; reference; }` secret references, a path string outside `/nix/store` in `environmentFile` (Linux/systemd only), or a credential broker at runtime.
4. **Validate every edit before switching.** Run `nix flake check` when the flake exports a T3 check (as the `iced-t3` starter template does via `checks.<system>.t3`); in downstream flakes without a check output, build the Home Manager, NixOS, or nix-darwin activation package (or `compiledManifest`) instead. Nix evaluation rejects plaintext secrets before anything enters `/nix/store`. At build time, `t3-oracle` validates declared server settings and managed policy (`t3 policy settings` and `t3 policy check`) plus provider and role references against the pinned `t3` binary, failing the build on renamed or removed server keys (`desktopSettings` and `clientSettings` only receive type checks for known schema keys).
5. **Keep `ModelSelection` atomic and guard fork features.**
   - Configure model and thinking or effort choices with `programs.t3.models` and `programs.t3.roles` (or `settings.<mode>.*ModelSelection`), never with `settings.leaves`.
   - Declare provider instances under `programs.t3.providers.<id>`. Set `ownership = "leaves"` when user-added keys should survive.
   - Guard fork-only features with `runtime.requiredFeatures` or `providers.<id>.fork.{sensitive,selfTextGeneration}`.

## Option and path map

- **Settings:** `programs.t3.settings.{default,enforce,seedOnce,leaves,setMembers}` (`settings.json`), `desktopSettings.{default,enforce,seedOnce,leaves}` (`desktop-settings.json`), `clientSettings.{default,enforce,seedOnce,leaves}` (`client-settings.json`), and `keybindings.{default,enforce,retire}` (`keybindings.json`).
- **Providers and MCP:** `programs.t3.providers.<id>`, `providerModelPreferencesMode`, and `mcpServers.<name>`.
- **Models and roles:** `programs.t3.models.<name>` (`t3`, plus optional `claude`, `codex`, and `agy`), `roles.<slot>` (`default`, `textGeneration`, `fallback`, `reviewGuide`, `sourceControlWriter`, `speechPostProcessing`), `rolesMode`, and read-only `resolvedRoles`.
- **Themes and migrations:** `programs.t3.themes.<id>` (copied as regular files to `<stateDir>/themes/<id>.json`), `defaultTheme`, `defaultThemeMode`, and `migrations`.
- **Server and policy:** `programs.t3.server.*` (Home Manager `launchd` or `systemd`), `services.t3.*` (NixOS system service), and `policy.*` (`/etc/t3code/policy.json` on NixOS, `/Library/Application Support/T3Code/policy.json` on nix-darwin).

## Common workflows

### Change a setting or model

1. Look up exact setting keys and built-in defaults with `iced-t3 settings <filter>`.
2. Edit `programs.t3.*` in Nix.
3. Validate against the pinned `t3` binary by running `nix flake check` (when the flake exports a T3 check such as `checks.<system>.t3`) or building the Home Manager, NixOS, or nix-darwin activation package (or `compiledManifest`).
4. Rebuild and switch Home Manager, NixOS, or nix-darwin.

### Reconcile drift after UI edits

1. Run `iced-t3 diff` to inspect diverged `default` units and pending changes.
2. To keep UI edits in Nix, run `iced-t3 freeze` and paste the desired attrsets into `programs.t3.*`. Then validate (with `nix flake check` when the flake exports a T3 check, or by building the activation package) and rebuild.
3. To discard UI edits and restore the Nix declaration, run `iced-t3 adopt --operation-id <id>` or `iced-t3 adopt --all`.

### Upgrade T3 Code

1. Inside the `iced-t3` repository, run `nix run .#t3-bump`. In a downstream flake pinning a fork release, run `nix run --inputs-from . iced-t3#t3-bump -- --repo OWNER/NAME --tag TAG --output releases/fork.json`.
2. When bumping `releases/upstream.json` inside the `iced-t3` repository, run `just regenerate-examples` to rebuild the compiled example manifests. Downstream flakes skip this step.
3. Run `nix flake check` (or build the activation package or `compiledManifest` in downstream flakes without a T3 check output) and update any retired or renamed server keys reported with their `programs.t3.*` option path.
