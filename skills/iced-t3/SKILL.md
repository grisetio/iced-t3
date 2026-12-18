---
name: iced-t3
description: Configure T3 Code settings, models, effort or thinking levels, providers, MCP servers, keybindings, themes, or managed policy, and diagnose settings drift on machines managed by iced-t3.
---

# iced-t3

Manage T3 Code declaratively through Nix (`programs.t3.*`, or `services.t3.*` on NixOS) instead of editing writable profile files directly.

## Commands

- `iced-t3 settings [FILTER] [--json]`: List manageable T3 server settings with current Nix ownership (`enforce`, `default`, `seedOnce`, `unmanaged`) and built-in defaults.
- `iced-t3 freeze [--target server|desktop|client|keybindings|all] [--mode default|enforce] [--format nix|json] [--include-managed]`: Capture live UI edits from disk into scrubbed, ready-to-paste Nix attrsets.
- `iced-t3 diff [--json]`: Compare the compiled Nix manifest against live profile files and the ledger without modifying disk.
- `iced-t3 adopt [--operation-id <id> ... | --all]`: Restore Nix declarations onto disk over diverged UI edits (`--all` resets diverged `default` units and never overwrites `seedOnce`).
- `t3-bump [--repo OWNER/NAME] [--tag TAG] [--output PATH] [--check] [--verify-downloads]`: Pin a T3 Code GitHub release into `releases/upstream.json` (or a custom file).

Legacy wrappers `iced-t3-diff` and `iced-t3-adopt` invoke the same diff and adopt actions.

Do not confuse `freeze` and `adopt`: `freeze` captures live disk edits into Nix, while `adopt` overwrites diverged disk edits with the current Nix declaration.

## Core rules

1. **Edit Nix, never live profile JSON.** Declare changes under `programs.t3.*` (or `services.t3.*` / `programs.t3.policy.*`). Never hand-edit `settings.json`, `desktop-settings.json`, `client-settings.json`, or `keybindings.json`, and never symlink `/nix/store` files over them.
2. **Choose the right ownership mode.**
   - `default`: Apply Nix updates while disk matches the last applied form; preserve user UI edits and UI resets back to built-in defaults across restarts.
   - `enforce`: Converge disk to the Nix value on every activation and server restart; retire unconditionally when removed from Nix.
   - `seedOnce`: Write once on a fresh profile, never overwrite, and never retire (`retire = "none"`).
3. **Keep plaintext secrets out of Nix.** Never put API keys, bearer tokens, `T3CODE_AUTH_TOKEN`, or `user:password@` URLs into manifests, policy settings, or `server.environment`. Use `{ provider; reference; }` secret references, a runtime file path string in `environmentFile` outside `/nix/store` (Linux/systemd only), or `latch`.
4. **Validate every edit with `nix flake check`.** The build-time oracle checks `t3 policy settings`, `t3 policy check`, provider and role references, and secret guards against the pinned `t3` binary.
5. **Keep `ModelSelection` atomic and guard fork features.**
   - Configure model and thinking or effort choices via `programs.t3.models` + `programs.t3.roles` (or `settings.<mode>.*ModelSelection`), never via `settings.leaves`.
   - Declare provider instances under `programs.t3.providers.<id>` (use `ownership = "leaves"` if user-added keys should survive).
   - Keep fork-only features behind explicit `runtime.requiredFeatures` or `providers.<id>.fork.{sensitive,selfTextGeneration}`.

## Option and path map

- **Settings:** `programs.t3.settings.{default,enforce,seedOnce,leaves,setMembers}` (`settings.json`), `desktopSettings.*` (`desktop-settings.json`), `clientSettings.*` (`client-settings.json`), `keybindings.{default,enforce,retire}` (`keybindings.json`).
- **Providers and MCP:** `programs.t3.providers.<id>`, `providerModelPreferencesMode`, `mcpServers.<name>`.
- **Models and roles:** `programs.t3.models.<name>` (`t3`, plus optional `claude`, `codex`, `agy`), `roles.<slot>` (`default`, `textGeneration`, `fallback`, `reviewGuide`, `sourceControlWriter`, `speechPostProcessing`), `rolesMode`, and read-only `resolvedRoles`.
- **Themes and migrations:** `programs.t3.themes.<id>` (copied as regular files to `<stateDir>/themes/<id>.json`), `defaultTheme`, `defaultThemeMode`, `migrations`.
- **Server and policy:** `programs.t3.server.*` (Home Manager `launchd`/`systemd`), `services.t3.*` (NixOS system service), and `policy.*` (`/etc/t3code/policy.json` on NixOS, `/Library/Application Support/T3Code/policy.json` on nix-darwin).

## Common workflows

### Change a setting or model

1. Look up exact setting keys and built-in defaults with `iced-t3 settings <filter>`.
2. Edit `programs.t3.*` in Nix.
3. Run `nix flake check` to validate against the pinned `t3` binary.
4. Rebuild and switch Home Manager, NixOS, or nix-darwin.

### Reconcile drift after UI edits

1. Run `iced-t3 diff` to inspect diverged `default` units and pending changes.
2. To keep UI edits in Nix, run `iced-t3 freeze`, paste the desired attrsets into `programs.t3.*`, then run `nix flake check` and rebuild.
3. To discard UI edits and restore the Nix declaration, run `iced-t3 adopt --operation-id <id>` (or `iced-t3 adopt --all`).

### Upgrade T3 Code

1. Run `nix run .#t3-bump` (or pass `--repo` and `--tag` for a fork release).
2. Run `nix flake check` and update any retired or renamed keys reported with their `programs.t3.*` option path.
