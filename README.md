<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/logo-light.png">
    <img alt="iced-T3" src="assets/logo-light.png" width="200">
  </picture>
</p>

<h1 align="center">iced-T3</h1>

<p align="center">
  Put <a href="https://t3.codes">T3 Code</a> on ice with Nix.
</p>

<p align="center">
  <a href="https://github.com/grisetio/iced-t3/actions/workflows/ci.yml"><img src="https://github.com/grisetio/iced-t3/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

`iced-t3` is a declarative Nix adapter for T3 Code across Home Manager, NixOS, and nix-darwin. It requires zero patches to T3 Code. At build time, it validates declared server settings and managed policy against the pinned `t3` binary, checks provider and role references, and type-checks known desktop and client settings. At runtime, it reconciles profile files on disk without overwriting user tweaks or breaking model selections.

## Why iced-t3

- **Build-time validation against the pinned binary.** During Nix evaluation, `iced-t3` rejects plaintext secrets before any manifest can enter `/nix/store`. During the Nix build, `t3-oracle` runs `t3 policy settings` and `t3 policy check` against the pinned `t3` binary for declared server settings and managed policy, confirms that every `*ModelSelection` points to an enabled provider instance, and type-checks known desktop and client settings.
- **Three-way reconciliation for sparse saves.** T3 writes `settings.json`, `desktop-settings.json`, `client-settings.json`, and `keybindings.json` at runtime, and omits keys that match built-in defaults. `iced-t3` never symlinks store paths over those files. Instead, `t3-reconcile` locks the profile, records previously applied forms in a ledger, and commits changes in two phases with `O_NOFOLLOW` and regular-file checks.
- **Atomic `ModelSelection` updates.** Every `*ModelSelection` object couples `instanceId`, `model`, and `options`. `iced-t3` replaces the whole object at once so a Nix update never mixes a provider from disk with a model slug or option list from another provider.
- **Cross-platform server management.** The modules configure a `launchd` agent on macOS, a `systemd` user service on Linux, or an isolated system service on NixOS. They also write native managed policies on NixOS and nix-darwin.
- **Upstream-first with explicit fork guards.** Stock `pingdotgg/t3code` releases and external packages that provide a `t3` binary, such as `numtide/llm-agents.nix`, work by default. Fork-only options stay opt-in behind build-time checks for feature markers in the binary (`runtime.requiredFeatures` and `providers.<id>.fork.*`).

Supported systems: `aarch64-darwin`, `x86_64-linux`, and `aarch64-linux`.

## Comparison

| Capability | `iced-t3` | Home Manager `programs.t3code` | `caniko/nix-t3code` |
| --- | --- | --- | --- |
| Build-time validation | Validates server settings and managed policy against pinned `t3` (`t3 policy check`), type-checks known UI keys, and rejects plaintext secrets during Nix evaluation | None (freeform JSON; no `t3 policy check`) | None (no `t3 policy check`) |
| Settings reconciliation | Reconciles sparse saves three ways (`default`, `enforce`, `seedOnce`) with two-phase commits | Defaults to mutable JSON (`mutableUserSettings`, `mutableKeybindings`, `mutableClientSettings`) and merges Nix values over live JSON on activation (`jq`, Nix wins; no three-way tracking for sparse saves) | Home Manager module with enforced keys and seeded defaults on writable settings files (no three-way updates for sparse saves or two-phase commits) |
| Models and shared roles | Updates `*ModelSelection` atomically with shared `models`, `roles`, and `resolvedRoles` | Raw JSON keys | Raw config |
| Platforms and managed policy | Supports Home Manager, NixOS (`services.t3` and `/etc/t3code/policy.json`), and nix-darwin (`/Library/Application Support/T3Code/policy.json`) | Home Manager only (includes `server` for `systemd` or `launchd` and themes with checks for reserved IDs; no managed policy on NixOS or nix-darwin) | Home Manager and NixOS (`nixosModules.t3codeServer` with an unvalidated `policyFile` for `/etc/t3code/policy.json`; no nix-darwin managed policy) |
| CLI for drift and capture | Ships the `iced-t3` CLI (`settings`, `freeze`, `diff`, `adopt`) and an agent skill | None | None |

## Quickstarts

Scaffold a starter flake with `nix flake init -t github:grisetio/iced-t3`. Edit `username` in `flake.nix` (it defaults to `"alice"`), validate with `nix flake check` (which builds `checks.<system>.t3`), and switch with `home-manager switch --flake .#<system>` (`aarch64-darwin`, `x86_64-linux`, `aarch64-linux`, or `.#default` on `aarch64-darwin`).

Or add `iced-t3` directly as a flake input:

```nix
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    home-manager = {
      url = "github:nix-community/home-manager";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    iced-t3 = {
      url = "github:grisetio/iced-t3";
      inputs.nixpkgs.follows = "nixpkgs";
      inputs.home-manager.follows = "home-manager";
    };
  };
}
```

The module snippets below assume you pass `iced-t3` through `extraSpecialArgs` (Home Manager) or `specialArgs` (NixOS and nix-darwin), or import it directly from your flake outputs as in `templates/default`.

### Home Manager (macOS and Linux)

Import `iced-t3.homeManagerModules.default` in your Home Manager configuration. It installs the `iced-t3` CLI, runs the T3 server as a `launchd` agent on macOS or a `systemd` user service on Linux, and reconciles the profile before server startup (or during activation when you declare non-server targets or disable the server).

`pkgs.claude-code` is unfree in nixpkgs, so evaluating the example below requires `nixpkgs.config.allowUnfree = true;` (or replacing it with a free provider package).

```nix
{ iced-t3, pkgs, ... }:
{
  imports = [ iced-t3.homeManagerModules.default ];

  programs.t3 = {
    enable = true;

    providers = {
      codex = {
        driver = "codex";
        package = pkgs.codex;
        hiddenModels = [ "gpt-5-mini" ];
      };
      claudeAgent = {
        driver = "claudeAgent";
        package = pkgs.claude-code;
        ownership = "leaves";
        mode = "default";
      };
    };

    models = {
      primary = {
        t3 = {
          instanceId = "codex";
          model = "gpt-6-luna";
          options.reasoningEffort = "high";
        };
        codex = {
          model = "gpt-6-luna";
          reasoningEffort = "high";
        };
      };
      fast = {
        t3 = {
          instanceId = "claudeAgent";
          model = "claude-sonnet-4-6";
          options.effort = "low";
        };
        claude = {
          model = "claude-sonnet-4-6";
          effort = "low";
        };
      };
    };

    roles = {
      default = [ "primary" "fast" ];
      textGeneration = "fast";
    };

    settings = {
      default = {
        automaticGitFetchInterval = 60000;
      };
      enforce = {
        branchNamePrefix = "feat";
      };
      leaves.storageCleanup = {
        mode = "default";
        value = {
          logsAfterDays = 14;
          worktreeOnMerge = false;
        };
      };
    };

    server = {
      enable = true;
      host = "127.0.0.1";
      port = 3773;
    };
  };
}
```

### NixOS

On NixOS you can run T3 in either of two modes:

1. **User service via Home Manager.** Use the Home Manager snippet above with `programs.t3.server.enable = true`. Home Manager creates `systemd.user.services.t3`, reconciles `~/.t3/userdata`, and installs the `iced-t3` CLI.
2. **Isolated system service via `nixosModules.default`.** Run `services.t3` as a dedicated system user with `/var/lib/t3` and an `environmentFile` path outside `/nix/store`. To reuse a Home Manager user's compiled manifest and server flags, set `programs.t3.server.packageOnly = true` in Home Manager and `services.t3.fromHomeManagerUser` in NixOS.

```nix
{ iced-t3, pkgs, ... }:
{
  imports = [ iced-t3.nixosModules.default ];

  home-manager.users.alice = {
    imports = [ iced-t3.homeManagerModules.default ];
    programs.t3 = {
      enable = true;
      providers.codex = {
        driver = "codex";
        package = pkgs.codex;
      };
      server = {
        packageOnly = true;
        port = 3773;
      };
      policy = {
        enable = true;
        organization = "Example Corp";
        settings.automaticGitFetchInterval = 60000;
      };
    };
  };

  services.t3 = {
    enable = true;
    createUser = true;
    fromHomeManagerUser = "alice";
    environmentFile = "/run/secrets/t3.env";

    policy = {
      enable = true;
      fromHomeManagerUser = "alice";
    };
  };
}
```

On NixOS, `programs.t3.policy.*` is an alias for `services.t3.policy.*`. When enabled, it writes the validated managed policy to `/etc/t3code/policy.json`.

### nix-darwin

On macOS, pair `iced-t3.homeManagerModules.default` with `iced-t3.darwinModules.default` when you want a machine-wide managed policy at `/Library/Application Support/T3Code/policy.json`.

```nix
{ iced-t3, ... }:
{
  imports = [ iced-t3.darwinModules.default ];

  programs.t3.policy = {
    enable = true;
    fromHomeManagerUser = "alice";
  };
}
```

To declare policy settings directly in nix-darwin instead of reusing a Home Manager user, omit `fromHomeManagerUser` and set `organization`, `settings`, `limits`, or `supportUrl` under `programs.t3.policy`. If you later disable `programs.t3.policy.enable`, `removeManagedOnDisable` (true by default) deletes `/Library/Application Support/T3Code/policy.json` only when its SHA-256 digest still matches the file that `iced-t3` installed.

## Day-to-day workflow

By default, Home Manager installs `iced-t3` along with compatibility wrappers `iced-t3-diff` and `iced-t3-adopt` (controlled by `programs.t3.helpers.enable`).

- **`iced-t3 settings [FILTER] [--json]`**: List every manageable T3 server setting from the pinned runtime with its Nix ownership (`enforce`, `default`, `seedOnce`, `mixed`, or `unmanaged`) and built-in default. Pass a case-insensitive substring or glob as `FILTER`, or pass `--json`.
- **`iced-t3 freeze [--target server|desktop|client|keybindings|all] [--mode default|enforce] [--format nix|json] [--include-managed]`**: Read profile files on disk and scrub credentials, tokens, bookkeeping, and ephemeral keys. Diff the remaining settings against built-in defaults and managed Nix units, then print ready-to-paste Nix attrsets for unmanaged tweaks and diverged `default` keys.
- **`iced-t3 diff [--json]`**: Compare the compiled manifest against the profile files and ledger on disk without modifying them.
- **`iced-t3 adopt (--operation-id <id> ... | --all) [--server-owner-db <path>] [--verbose]`**: Apply Nix declarations back onto disk over diverged UI edits. `--operation-id` accepts both operation IDs and `theme:<id>` values. `--all` never overwrites `seedOnce` values.

Keep `freeze` and `adopt` distinct: `freeze` captures live edits from disk into Nix, while `adopt` overwrites diverged edits on disk with what Nix declares.

Example `iced-t3 freeze` output:

```nix
# Frozen from /home/alice/.t3/userdata by iced-t3 freeze (T3 0.1.17)
# Targets: serverSettings, desktopSettings, clientSettings, keybindings; mode: default
# Skipped (never emitted): bookkeeping=1, credentials=1
{
  # Unmanaged: present in T3 but not declared in Nix
  programs.t3.settings.default.autoResumeLimitedThreads = true;
  programs.t3.desktopSettings.default.confirmQuit = "hold";
  # Diverged from declared default: T3 edits the declaration no longer matches; replace the declaration
  # declared at programs.t3.settings.default.automaticGitFetchInterval
  programs.t3.settings.default.automaticGitFetchInterval = 120000;
}
```

### Ownership modes

| Event | `default` | `enforce` | `seedOnce` | Unmanaged |
| --- | --- | --- | --- | --- |
| **First activation** | Writes the value if absent; preserves any value already on disk. | Writes the declared value. | Writes the value once if absent and never seeded before. | Leaves disk untouched. |
| **User edits setting in T3 UI** | Preserves the user value across restarts and future activations; reports it as diverged in `iced-t3 diff`. | Reverts disk to the Nix value on the next activation or server restart. | Preserves the user value permanently. | Leaves disk untouched. |
| **User resets setting to built-in default in T3 UI** | Treats absence on disk as a deliberate reset; skips reapplying the Nix value. | Reverts disk to the Nix value on the next activation or server restart. | Preserves absence on disk permanently. | Leaves disk untouched. |
| **You update the value in Nix** | Applies the update if the user has not edited or reset the key; skips it if diverged. | Converges disk to the new value. | Ignores the update once the profile is seeded. | Leaves disk untouched. |
| **You remove the setting from Nix** | Retires the key from disk only if disk still matches the form Nix last applied; keeps user edits. | Retires the key according to the operation's `retire` policy. | Keeps the key on disk (`retire` is always `"none"`). | Leaves disk untouched. |

## Option reference

### Core paths and runtime (`programs.t3.*`)

| Option | Default | Purpose |
| --- | --- | --- |
| `enable` | `false` | Enable declarative T3 Code configuration. |
| `runtime.package` | `iced-t3.packages.${system}.t3-runtime` | Pinned T3 runtime used for validation and server execution. |
| `runtime.requiredFeatures` | `[ ]` | Feature names such as `"environmentTags"` or `"elevation"`, or `{ name; markers; }` checks verified against the binary at build time. |
| `runtime.introspection` | `null` | Optional prebuilt derivation holding introspection JSON. Built from `runtime.package` when `null`. |
| `reconcilerPackage` | `iced-t3.packages.${system}.t3-reconcile` | Reconciler binary applied at activation and before server startup. |
| `baseDir` | `"${config.home.homeDirectory}/.t3"` | Base directory for T3 Code (`T3CODE_HOME`). |
| `stateDir` | `"${baseDir}/userdata"` | Profile directory holding JSON settings and themes. |
| `exportHomeEnv` | `true` | Export `T3CODE_HOME = baseDir` to the session and server environment. |
| `helpers.enable` | `enable && reconcilerPackage != null` | Install `iced-t3`, `iced-t3-diff`, and `iced-t3-adopt` on Home Manager. |
| `activation.enable` | `enable && hasReconciler && !server.packageOnly && (!server.enable \|\| hasNonServerTargets)` | Reconcile the profile during Home Manager activation. |

### Settings targets (`programs.t3.*`)

- **`settings.{enforce, default, seedOnce, leaves, setMembers}`**: Reconciles `settings.json` (`0600`). Dotted top-level keys split into path segments. Use `leaves.<key> = { value; mode ? "default"; retire ? null; }` to own object leaves independently. Use `setMembers.<key> = { value; mode ? "default"; retire ? null; }` for arrays where user-added entries should survive.
- **`desktopSettings.{enforce, default, seedOnce, leaves}`**: Reconciles `desktop-settings.json` (`0600`).
- **`clientSettings.{enforce, default, seedOnce, leaves}`**: Reconciles `client-settings.json` (`0600`).
- **`keybindings.{enforce, default, retire}`**: Reconciles `keybindings.json` (`0644`). Each rule is `{ key; command; when ? null; }`. Set either `enforce` or `default`, not both. `retire` defaults to `"removeOwnedMembers"` and also accepts `"none"`.
- **`extraOperations`**: Raw operations appended verbatim to the manifest (see [manifest/README.md](manifest/README.md)).

### Providers, MCP servers, models, and roles

- **`providers.<id>`**: Declares `providerInstances.<id>`.
  - Core fields: `driver`, `enabled` (default `true`), `displayName`, `package` or `binaryPath` (mutually exclusive; prefer `package = pkgs.<pkg>;` or `binaryPath = lib.getExe pkgs.<pkg>;`), `launchArgs` (a string or a shell-escaped list), `homePath`, `customModels`, `hiddenModels`, `modelOrder`, `environment` (a list of `{ name; value; sensitive ? false; }`), and `extraConfig`.
  - Ownership and fork options: `mode` (`"enforce"` or `"default"`, default `"enforce"`), `ownership` (`"recordEntry"` or `"leaves"`, default `"recordEntry"`), `retire`, `fork.sensitive`, and `fork.selfTextGeneration`.
- **`providerModelPreferencesMode`**: Ownership mode for `providerModelPreferences.<id>` entries compiled from `hiddenModels` and `modelOrder` (default `"default"`).
- **`mcpServers.<name>`**: Declares `mcpServers.<name>`. Supports `enabledByDefault` (default `true`), canonical `transport`, stdio shorthand (`command`, `args`, `env`), or HTTP shorthand (`url`, `headers`), plus `mode` (default `"enforce"`) and `retire`.
- **`models.<name>`**: Named entry in the model registry with `t3 = { instanceId; model; options ? { }; }` plus optional equivalents for other harnesses: `claude = { model; effort ? null; extra ? { }; }`, `codex = { model; reasoningEffort ? null; extra ? { }; }`, and `agy = { model; effort ? null; extra ? { }; }`.
- **`roles.<slot>`** and **`rolesMode`** (default `"default"`): Assigns models to T3's six role slots (`default`, `textGeneration`, `fallback`, `reviewGuide`, `sourceControlWriter`, `speechPostProcessing`). Each slot accepts a model name, a preference list of model names where the first enabled provider wins, a direct `{ instanceId; model; options ? { }; }`, or `{ selection | rawSelection; mode ? null; retire ? null; allowExternalInstance ? false; }`.
- **`resolvedRoles`** (read-only): Exposes the winning selection for each slot (`{ modelName; t3; t3Options; mode; claude; codex; agy; }`, or `null` if unset). Other Home Manager modules can read it to share one model and effort table across T3, Claude Code, Codex, and Antigravity:

```nix
let
  primary = config.programs.t3.resolvedRoles.default;
  fast = config.programs.t3.resolvedRoles.textGeneration;
in
{
  codexModel = primary.codex.model;
  codexEffort = primary.codex.reasoningEffort;
  claudeModel = fast.claude.model;
  claudeEffort = fast.claude.effort;
}
```

### Themes and migrations

- **`themes.<id>`**: Copies theme JSON files as regular files to `<stateDir>/themes/<id>.json` (`0644`, never symlinked). Accepts a Nix path literal, a raw theme attrset, or `{ source | settings; mode ? "enforce"; retire ? null; }`. Limits are 616,384 bytes per theme, 32 themes, and 2 MiB total. IDs cannot collide with T3's 14 built-in theme IDs.
- **`defaultTheme`** and **`defaultThemeMode`** (default `"default"`): Sets `defaultTheme` and a deterministic `defaultThemeSetAt` marker in `settings.json`.
- **`migrations`**: One-time profile migrations run before reconciliation (`{ id; version ? 1; target ? "serverSettings"; kind; params; }`), with `kind` in `"importLegacySeedLedger"`, `"removeKey"`, or `"removeRecordEntry"`.

### Server and managed policy

- **Shared server options (`programs.t3.server.*` on Home Manager and `services.t3.*` on NixOS)**: `enable`, `serviceName` (`"t3"`), `host` (`"127.0.0.1"`), `port` (`3773`), `tailscaleServe`, `tailscaleServePort`, `lan`, `serverOwnerDb`, `extraArgs`, `environment`, `environmentFile` (Linux/systemd only, outside `/nix/store`), `logStdout` (`false`, so pairing tokens are not logged by default), `restart` (`"on-failure"`), `restartSec` (`5`), and `extraServiceConfig`.
- **Home Manager additions (`programs.t3.server.*`)**: `packageOnly`, `workingDirectory`, `stdoutLogPath`, `stderrLogPath`, `keepAlive`, and `runAtLoad`.
- **NixOS additions (`services.t3.*`)**: `fromHomeManagerUser`, `runtimePackage`, `reconcilerPackage`, `compiledManifest`, `user` (`"t3"`), `group` (`"t3"`), `createUser` (`false`), `baseDir` (`"/var/lib/t3"`), `stateDir`, `slice`, and `policy.*`.
- **Managed policy (`programs.t3.policy.*`, aliased to `services.t3.policy.*` on NixOS)**: `enable`, `runtimePackage`, `introspection`, `organization` (`"iced-t3"`), `supportUrl`, `settings`, `limits`, and read-only `policyFile`. Raw JSON values in `settings` default to `{ locked = true; value = ...; }`, or you can pass `{ locked = false; value = ...; }`. NixOS and nix-darwin add `fromHomeManagerUser`, and nix-darwin adds `removeManagedOnDisable` (default `true`).

## Flake outputs

- **Packages (`packages.<system>.*`)**: `default` (`t3-runtime`), `t3-runtime`, `t3-bump`, `t3-oracle`, `t3-reconcile`, `iced-t3`, and `skill` (`$out/SKILL.md`).
- **Modules**: `homeManagerModules.{default,t3}`, `nixosModules.{default,t3}`, and `darwinModules.{default,t3}`.
- **Templates**: `templates.default` (`nix flake init -t github:grisetio/iced-t3`).
- **Library (`lib.*`)**: `defaultFeatureMarkers`, `featureMarkers`, `resolveT3Binary`, `mkT3Runtime`, `checkRuntimeFeatures`, `introspectRuntime`, `validateManifest`, `compileManifest`, `assertNoManifestSecrets`, `manifestSchema`, and `skillDir` (`./skills/iced-t3`).

## Security

Never put plaintext secrets, API keys, bearer tokens, `T3CODE_AUTH_TOKEN`, or `user:password@` URLs in Nix manifests, policy settings, or `server.environment`. `iced-t3` rejects secret values during Nix evaluation before any file is written to the world-readable `/nix/store`. Instead:

- Use T3 secret references (`{ provider = "1password"; reference = "op://vault/item/field"; }`) in settings that support them.
- Leave secret MCP headers and environment entries empty in Nix and populate them at runtime.
- Deliver server secrets through `environmentFile` (Linux/systemd only) as a path string outside `/nix/store` (such as `"/run/secrets/t3.env"`, never a Nix path literal) or through a credential broker at runtime.

See [SECURITY.md](SECURITY.md) for vulnerability reporting.

## Upgrading T3 Code

To bump the upstream runtime that `iced-t3` itself pins, run these steps inside this repository. `t3-bump` rewrites `releases/upstream.json`, and `just regenerate-examples` rebuilds `manifest/examples/minimal-compiled.json` and `manifest/examples/full-compiled.json` from the new `t3-runtime`. `nix flake check` fails if those files drift from the pinned runtime.

```sh
nix run .#t3-bump
just regenerate-examples
nix flake check
```

The `bump-t3.yml` workflow is scheduled every 30 minutes (GitHub may delay or skip scheduled runs) and runs the same steps. When a new release appears, it opens a pull request that auto-merges once all CI checks pass.

Downstream flakes that pin their own release (for example `releases/fork.json`) have no compiled example manifests. They run `nix run --inputs-from . iced-t3#t3-bump` with `--repo` and `--output` as shown below, then run `nix flake check` (if the flake exports a T3 check such as `checks.<system>.t3`, as `templates/default` does) or build the Home Manager, NixOS, or nix-darwin activation package (or `compiledManifest`).

Useful `t3-bump` options:

- Check in CI whether `releases/upstream.json` is stale without writing: `nix run .#t3-bump -- --check`
- Download and hash every platform tarball instead of trusting digests from the GitHub API: `nix run .#t3-bump -- --verify-downloads`
- Pin a specific upstream tag or a fork release:

```sh
nix run --inputs-from . iced-t3#t3-bump -- \
  --repo owner/t3code \
  --tag v1.2.3-fork.1 \
  --output releases/fork.json
```

Pass a custom release pin to `programs.t3.runtime.package` with `iced-t3.lib.mkT3Runtime { inherit pkgs; release = ./releases/fork.json; extraFeatures = [ "environmentTags" ]; }`.

During validation (via `nix flake check` when your flake exports a T3 check, or when building your activation package or `compiledManifest`), `t3-oracle` introspects the new `t3` binary (`t3 policy settings`) and validates declared server settings and managed policy (`t3 policy check`) plus all provider and role references. New T3 server settings work without module changes, and renamed or removed server keys fail the build and print the offending `programs.t3.*` option path. `desktopSettings` and `clientSettings` receive type checks for known schema keys; unknown or renamed keys in those two targets are not rejected by `t3 policy check`.

## Agent skill integration

`iced-t3` ships an agent skill (`skills/iced-t3/SKILL.md`) that tells coding agents how to inspect settings, freeze UI edits into Nix, diagnose drift, and follow ownership and secret rules. Wire `iced-t3.packages.${system}.skill` (or `iced-t3.lib.skillDir`) into Home Manager:

```nix
{ iced-t3, pkgs, ... }:
let
  icedT3Skill = iced-t3.packages.${pkgs.stdenv.hostPlatform.system}.skill;
in
{
  home.file = {
    ".claude/skills/iced-t3".source = icedT3Skill;
    ".agents/skills/iced-t3".source = icedT3Skill;
    ".gemini/config/skills/iced-t3".source = icedT3Skill;
  };
}
```
