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

`iced-t3` is a declarative Nix adapter for T3 Code across Home Manager, NixOS, and nix-darwin. It ships as one native [Blood](https://github.com/grisetio/blood-nix) binary (`iced-t3`, with `t3-reconcile`, `t3-oracle`, and `t3-bump` entrypoints) and requires zero patches to T3 Code. The runtime packages (`iced-t3` and `t3-reconcile`) have zero Python and zero Node dependencies in their Nix closure.

## Why iced-t3

- **Native Blood runtime with zero Python or Node in the runtime closure.** Built hermetically with `github:grisetio/blood-nix`, `iced-t3` and `t3-reconcile` link only libc and SQLite. Build-time codec checks (`nodejs-slim_26`) stay strictly inside `t3-oracle` and never enter the runtime closure.
- **Full build-time validation across all targets.** During Nix evaluation, one declarative secret guard (`data/secret-rules.json`) rejects plaintext secrets across server, client, desktop, MCP arguments, nested `projectSettingsOverrides.*.mcpServers.*`, percent-encoded URL queries, theme CSS, server `extraArgs`, and managed policy metadata before anything enters `/nix/store`. At build time, `t3-oracle` runs `t3 policy settings` and `t3 policy check` against the pinned `t3` binary and runs upstream's exact TypeScript schemas (`releases/upstream.codec.mjs`) to validate `clientSettings`, `desktopSettings`, `keybindings`, theme CSS, and `defaultSidebarRowLayout`.
- **Crash-safe three-way reconciliation for sparse and dense files.** T3 writes `settings.json`, `desktop-settings.json`, `client-settings.json`, `keybindings.json`, and `themes/*` at runtime. `iced-t3` never symlinks `/nix/store` files over writable profile files. Instead, `t3-reconcile` uses `O_NOFOLLOW`, regular-file checks, `flock`, SQLite `serverOwnerDb` coordination, and two-phase commits with `F_FULLFSYNC` on macOS. For dense `client-settings.json`, `unsetForms` and the one-time `reconcile-dense-defaults` migration let first-time defaults apply cleanly without clobbering later user resets.
- **Desktop deferral and live server seeds.** Setting `programs.t3.desktop.enable = true` inspects T3 Desktop's `SingletonLock` without following the symlink, defers Desktop-owned targets while Desktop is running, and wires a `systemd` `.path` unit (Linux) or `launchd` `WatchPaths` agent (macOS) to apply deferred writes on exit. For appearance, themes, and sidebar layout across both Desktop and Web clients, `defaultTheme`, `defaultAppearance`, and `defaultSidebarRowLayout` coordinate monotonic UTC millisecond companion timestamps.
- **Complete chrome, theme assets, and custom frontends.** Declare custom themes with `css`, `cssFile`, and binary `background` images (`.webp`, `.png`, `.jpg`, `.jpeg` up to 16 MiB with background precedence conflict detection), set Desktop's `desktop.customFrontend.directory` in recoverable `default` mode, or wrap `t3 serve` with `iced-t3.lib.withCustomClient`.
- **Automatic `#58867` tracking.** Until `pingdotgg/t3code#58867` lands server-to-client sync, `iced-t3` tracks `capabilities.serverClientSettingsSync` per runtime (`supported`, `unsupported`, or `unknown`), blocks silent no-op standalone-server `clientSettings` and `desktopSettings` declarations at evaluation time, and automatically holds bump PR auto-merge if `#58867` status changes.
- **Upstream-first with explicit fork guards.** Stock `pingdotgg/t3code` releases and external packages that provide a `t3` binary work by default. Fork-only options stay opt-in behind build-time binary marker checks (`runtime.requiredFeatures` and `providers.<id>.fork.*`).

Supported systems: `aarch64-darwin`, `x86_64-linux`, and `aarch64-linux`.

## Comparison

| Capability | `iced-t3` | Home Manager `programs.t3code` | `caniko/nix-t3code` |
| --- | --- | --- | --- |
| Runtime dependencies | Native Blood binary (zero Python, zero Node in runtime closure) | Shell and `jq` activation script | Shell and `jq` activation script |
| Build-time validation | Validates server settings and managed policy against pinned `t3` (`t3 policy check`), runs upstream schemas (`upstream.codec.mjs`) on client, desktop, keybindings, CSS, and sidebar layout, and rejects secrets at eval | None (freeform JSON; no `t3 policy check`) | None (no `t3 policy check`) |
| Settings reconciliation | Three-way (`default`, `enforce`, `seedOnce`) with two-phase commits, Desktop `SingletonLock` deferral, SQLite `serverOwnerDb`, and dense `client-settings.json` support | Overwrites mutable JSON on activation (`jq`, Nix wins; no three-way tracking) | Enforced keys and seeded defaults without three-way sparse tracking or crash journals |
| Themes, chrome, and frontends | Theme JSON, `css`/`cssFile`, background images, coupled `defaultTheme`/`defaultAppearance` stamps, `defaultSidebarRowLayout`, `desktop.customFrontend`, and `lib.withCustomClient` | Theme JSON with reserved ID checks | Theme JSON |
| Platforms and managed policy | Home Manager, NixOS (`services.t3` and `/etc/t3code/policy.json`), and nix-darwin (`/Library/Application Support/T3Code/policy.json`) | Home Manager only | Home Manager and NixOS (unvalidated `policyFile`) |
| CLI and agent skill | Omniscient `iced-t3` CLI (`settings`, `check`, `doctor`, `freeze`, `diff`, `adopt`) and `skills/iced-t3/SKILL.md` | None | None |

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

Import `iced-t3.homeManagerModules.default` in your Home Manager configuration. It installs the native `iced-t3` CLI, runs the T3 server as a `launchd` agent on macOS or a `systemd` user service on Linux, watches T3 Desktop's `SingletonLock` when `desktop.enable = true`, and reconciles the profile safely before server startup and during activation.

`pkgs.claude-code` is unfree in nixpkgs, so evaluating the example below requires `nixpkgs.config.allowUnfree = true;` (or replacing it with a free provider package).

```nix
{ iced-t3, pkgs, ... }:
{
  imports = [ iced-t3.homeManagerModules.default ];

  programs.t3 = {
    enable = true;
    desktop.enable = true;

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

    themes.aurora = {
      settings = {
        name = "Aurora";
        appearance = "dark";
        canvas = "#0b1021";
        accent = "#7ee787";
      };
      css = ''
        [data-slot="sidebar"] {
          opacity: 0.96;
        }
      '';
      background = ./themes/aurora-bg.webp;
    };
    defaultTheme = "aurora";
    defaultAppearance = "dark";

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

    clientSettings.default.timestampFormat = "24-hour";
    desktopSettings.default.updateChannel = "latest";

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

By default, Home Manager installs the native `iced-t3` binary along with compatibility wrappers `iced-t3-diff` and `iced-t3-adopt` (controlled by `programs.t3.helpers.enable`).

- **`iced-t3 settings [FILTER] [--target server|client|desktop|keybindings|themes|chrome|all] [--json]`**: Inspect every manageable server, client, and desktop setting, keybinding command, built-in and custom theme, and UI chrome hook (`THEME_CSS_HOOKS`, color roles, reach, `shadowedBy`, ownership, and defaults).
- **`iced-t3 check [--json]`**: Verify profile configuration, detect silent no-ops, report Desktop deferral status (`pending-desktop-exit`), flag shadowed theme backgrounds, and show `#58867` sync capability.
- **`iced-t3 doctor [--json]`**: Inspect lock state (`SingletonLock`, `.iced-t3.lock`, `serverOwnerDb`), pending commit journals, ledger schema version, and runtime capability status.
- **`iced-t3 freeze [--target server|desktop|client|keybindings|themes|all] [--mode default|enforce] [--format nix|json] [--output-dir DIR] [--include-managed]`**: Read profile files on disk, scrub credentials, tokens, bookkeeping, and ephemeral keys, and emit ready-to-paste Nix attrsets. Pass `--target themes --output-dir <dir>` to export custom theme JSON, CSS, and background assets.
- **`iced-t3 diff [--json] [--check]`**: Compare the compiled manifest against the profile files and ledger on disk without modifying them. `--check` exits `8` when changes, deferrals, or conflicts are pending.
- **`iced-t3 adopt (--operation-id <id> ... | --all) [--verbose]`**: Apply Nix declarations back onto disk over diverged UI edits. `--operation-id` accepts both operation IDs and `theme:<id>` values. `--all` never overwrites `seedOnce` values. Exits `8` with retry guidance when a selected override is deferred while T3 Desktop is running or blocked by pending recovery.

Global options (`--state-dir`, `--manifest`, `--introspection`, `--facts`, `--secret-rules`, `--reconciler`, `--server-owner-db`) work before or after any `iced-t3` command listed above. The maintenance commands `reconcile`, `oracle`, `bump`, and `bump-ci` take their own flags after the command name (see `iced-t3 <command> --help`). Home Manager exports `ICED_T3_SERVER_OWNER_DB` automatically when `programs.t3.server.serverOwnerDb` is set. Keep `freeze` and `adopt` distinct: `freeze` captures live edits from disk into Nix, while `adopt` overwrites diverged edits on disk with what Nix declares.

### Ownership modes

| Event | `default` | `enforce` | `seedOnce` | Unmanaged |
| --- | --- | --- | --- | --- |
| **First activation** | Writes the value if absent (or at built-in `unsetForms` on dense targets); preserves any customized value already on disk. | Writes the declared value. | Writes the value once if absent and never seeded before. | Leaves disk untouched. |
| **User edits setting in T3 UI** | Preserves the user value across restarts and future activations; reports it as diverged in `iced-t3 diff`. | Reverts disk to the Nix value on the next activation or server restart. | Preserves the user value permanently. | Leaves disk untouched. |
| **User resets setting to built-in default in T3 UI** | Treats absence or reset as deliberate; skips reapplying the Nix value. | Reverts disk to the Nix value on the next activation or server restart. | Preserves the reset permanently. | Leaves disk untouched. |
| **You update the value in Nix** | Applies the update if the user has not edited or reset the key; skips it if diverged. | Converges disk to the new value. | Ignores the update once the profile is seeded. | Leaves disk untouched. |
| **You remove the setting from Nix** | Retires the key from disk only if disk still matches the form Nix last applied; keeps user edits. | Retires the key according to the operation's `retire` policy. | Keeps the key on disk (`retire` is always `"none"`). | Leaves disk untouched. |

## Option reference

### Core paths, Desktop, and runtime (`programs.t3.*`)

| Option | Default | Purpose |
| --- | --- | --- |
| `enable` | `false` | Enable declarative T3 Code configuration. |
| `desktop.enable` | `false` | Enable T3 Desktop reconciliation with `SingletonLock` deferral and `systemd` `.path` / `launchd` `WatchPaths` retry. |
| `desktop.allowUnknownClientKeys` | `false` | Permit `clientSettings` keys absent from the selected runtime's catalog. |
| `desktop.customFrontend.directory` | `null` | Local Desktop frontend directory containing `index.html` (managed in `default` mode only). |
| `allowServerOnlyClientSettings` | `false` | Explicitly allow writing `client-settings.json` / `desktop-settings.json` on a standalone server without `desktop.enable`. |
| `runtime.package` | `iced-t3.packages.${system}.t3-runtime` | Pinned T3 runtime used for validation and server execution. |
| `runtime.requiredFeatures` | `[ ]` | Feature names such as `"environmentTags"`, `"hiddenOptionValues"`, `"serverClientSettingsSync"`, or `"elevation"`, or `{ name; markers; }` checks verified against the binary at build time. `"hiddenOptionValues"` is added automatically when `providers.<id>.hiddenOptionValues` is non-empty after normalization, or when raw `settings.*` or `extraOperations` declare `hiddenOptionValues` in `providerModelPreferences` (even as `{ }`). |
| `runtime.introspection` | `null` | Optional prebuilt derivation holding introspection JSON. Built from `runtime.package` when `null`. |
| `reconcilerPackage` | `iced-t3.packages.${system}.t3-reconcile` | Native Blood reconciler binary applied at activation and before server startup. |
| `baseDir` | `"${config.home.homeDirectory}/.t3"` | Base directory for T3 Code (`T3CODE_HOME`). |
| `stateDir` | `"${baseDir}/userdata"` | Profile directory holding JSON settings and themes. |
| `exportHomeEnv` | `true` | Export `T3CODE_HOME = baseDir` to the session and server environment. |
| `helpers.enable` | `enable && reconcilerPackage != null` | Install `iced-t3`, `iced-t3-diff`, and `iced-t3-adopt` on Home Manager. |
| `activation.enable` | `enable && hasReconciler && !server.packageOnly && (!server.enable \|\| hasNonServerTargets)` | Reconcile the profile during Home Manager activation. |

### Settings targets (`programs.t3.*`)

- **`settings.{enforce, default, seedOnce, leaves, setMembers}`**: Reconciles `settings.json` (`0600`). Dotted top-level keys split into path segments. Use `leaves.<key> = { value; mode ? "default"; retire ? null; }` to own object leaves independently. Use `setMembers.<key> = { value; mode ? "default"; retire ? null; }` for arrays where user-added entries should survive.
- **`desktopSettings.{enforce, default, seedOnce, leaves}`**: Reconciles `desktop-settings.json` (`0600`). `customFrontend` must use `default` mode.
- **`clientSettings.{enforce, default, seedOnce, leaves, migrateDenseDefaults}`**: Reconciles dense `client-settings.json` (`0600`). `migrateDenseDefaults` defaults to `true` when any client setting is managed in `default` mode, emitting the one-time `reconcile-dense-defaults` v1 migration.
- **`keybindings.{enforce, default, retire}`**: Reconciles `keybindings.json` (`0644`). Each rule is `{ key; command; when ? null; }`. Single-chord shortcuts only. Set either `enforce` or `default`, not both. `retire` defaults to `"removeOwnedMembers"` and also accepts `"none"`.
- **`extraOperations`**: Raw operations appended verbatim to the manifest (see [manifest/README.md](manifest/README.md)).

### Providers, MCP servers, models, and roles

- **`providers.<id>`**: Declares `providerInstances.<id>`.
  - Core fields: `driver`, `enabled` (default `true`), `displayName`, `package` or `binaryPath` (mutually exclusive; prefer `package = pkgs.<pkg>;` or `binaryPath = lib.getExe pkgs.<pkg>;`), `launchArgs` (a string or a shell-escaped list), `homePath`, `customModels`, `hiddenModels`, `hiddenOptionValues`, `modelOrder`, `environment` (a list of `{ name; value; sensitive ? false; }`), and `extraConfig`.
  - `hiddenOptionValues` (fork-only, default `{ }`): Option choices to hide in the model picker, as `{ <model>.<option id> = [ <choice id> ... ]; }`, for example `hiddenOptionValues.gpt-6-luna.reasoningEffort = [ "minimal" ];`. Duplicate choices and empty models or options are dropped. Model names and option ids must not be blank or `"outPath"`. A non-empty value adds `"hiddenOptionValues"` to the required runtime features, so the build fails on a runtime without it, including the pinned upstream release.
  - Ownership and fork options: `mode` (`"enforce"` or `"default"`, default `"enforce"`), `ownership` (`"recordEntry"` or `"leaves"`, default `"recordEntry"`), `retire`, `fork.sensitive`, and `fork.selfTextGeneration`.
- **`providerModelPreferencesMode`**: Ownership mode for `providerModelPreferences.<id>` entries compiled from `hiddenModels`, `hiddenOptionValues`, and `modelOrder` (default `"default"`).
- **`mcpServers.<name>`**: Declares `mcpServers.<name>`. Supports `enabledByDefault` (default `true`), canonical `transport`, stdio shorthand (`command`, `args`, `env`), or HTTP shorthand (`url`, `headers`), plus `mode` (default `"enforce"`) and `retire`.
- **`models.<name>`**: Named entry in the model registry with `t3 = { instanceId; model; options ? { }; }` plus optional equivalents for other harnesses: `claude = { model; effort ? null; extra ? { }; }`, `codex = { model; reasoningEffort ? null; extra ? { }; }`, and `agy = { model; effort ? null; extra ? { }; }`.
- **`roles.<slot>`** and **`rolesMode`** (default `"default"`): Assigns models to T3's six role slots (`default`, `textGeneration`, `fallback`, `reviewGuide`, `sourceControlWriter`, `speechPostProcessing`). Each slot accepts a model name, a preference list of model names where the first enabled provider wins, a direct `{ instanceId; model; options ? { }; }`, or `{ selection | rawSelection; mode ? null; retire ? null; allowExternalInstance ? false; }`.
- **`resolvedRoles`** (read-only): Exposes the winning selection for each slot (`{ modelName; t3; t3Options; mode; claude; codex; agy; }`, or `null` if unset). Other Home Manager modules can read it to share one model and effort table across T3, Claude Code, Codex, and Antigravity.

### Themes, server seeds, and migrations

- **`themes.<id>`**: Copies theme JSON and optional background assets as regular files to `<stateDir>/themes/<id>.json` and `<id>.<ext>` (`0644`, never symlinked). Accepts a Nix path literal, a raw theme attrset, or `{ source | settings; css ? null; cssFile ? null; background ? null; mode ? "enforce"; retire ? null; }`. Limits are 616,384 bytes per theme JSON, 100,000 characters of local-only CSS, 16 MiB per background (`.webp`, `.png`, `.jpg`, `.jpeg` with precedence `webp > png > jpg > jpeg`), 32 themes, and 2 MiB total JSON. IDs cannot collide with T3's reserved built-in theme IDs.
- **`defaultTheme`** and **`defaultThemeMode`** (default `"default"`): Sets `defaultTheme` and its coupled monotonic UTC millisecond timestamp (`defaultThemeSetAt`, sharing the `appearance-theme` group with `defaultAppearance` and absorbing legacy v1 `defaultThemeSetAt` units).
- **`defaultAppearance`** and **`defaultAppearanceMode`** (default `"default"`): Sets `defaultAppearance` (`"light"`, `"dark"`, or `"system"`) with its coupled `defaultAppearanceSetAt` timestamp.
- **`defaultSidebarRowLayout`** and **`defaultSidebarRowLayoutMode`** (default `"default"`): Sets `defaultSidebarRowLayout` (or `{}` for the stock layout) with its monotonic `defaultSidebarRowLayoutSetAt` timestamp.
- **`migrations`**: One-time profile migrations run before reconciliation (`{ id; version ? 1; target ? "serverSettings"; kind; params; }`), with `kind` in `"importLegacySeedLedger"`, `"removeKey"`, `"removeRecordEntry"`, or `"reconcileDenseDefaults"`.

### Server and managed policy

- **Shared server options (`programs.t3.server.*` on Home Manager and `services.t3.*` on NixOS)**: `enable`, `serviceName` (`"t3"`), `host` (`"127.0.0.1"`), `port` (`3773`), `tailscaleServe`, `tailscaleServePort`, `lan`, `serverOwnerDb` (passed to both activation and `exec` for SQLite coordination), `extraArgs`, `environment`, `environmentFile` (Linux/systemd only, outside `/nix/store`), `logStdout` (`false`, so pairing tokens are not logged by default), `restart` (`"on-failure"`), `restartSec` (`5`), and `extraServiceConfig`.
- **Home Manager additions (`programs.t3.server.*`)**: `packageOnly`, `workingDirectory`, `stdoutLogPath`, `stderrLogPath`, `keepAlive`, and `runAtLoad`.
- **NixOS additions (`services.t3.*`)**: `fromHomeManagerUser`, `runtimePackage`, `reconcilerPackage`, `compiledManifest`, `user` (`"t3"`), `group` (`"t3"`), `createUser` (`false`), `baseDir` (`"/var/lib/t3"`), `stateDir`, `slice`, and `policy.*`.
- **Managed policy (`programs.t3.policy.*`, aliased to `services.t3.policy.*` on NixOS)**: `enable`, `runtimePackage`, `introspection`, `organization` (`"iced-t3"`), `supportUrl`, `settings`, `limits`, and read-only `policyFile`. Raw JSON values in `settings` default to `{ locked = true; value = ...; }`, or you can pass `{ locked = false; value = ...; }`. NixOS and nix-darwin add `fromHomeManagerUser`, and nix-darwin adds `removeManagedOnDisable` (default `true`).

## Flake outputs

- **Packages (`packages.<system>.*`)**: `default` (`t3-runtime`), `t3-runtime`, `iced-t3`, `t3-reconcile`, `t3-oracle`, `t3-bump`, `blood-toolchain`, and `skill` (`$out/SKILL.md`).
- **Modules**: `homeManagerModules.{default,t3}`, `nixosModules.{default,t3}`, and `darwinModules.{default,t3}`.
- **Templates**: `templates.default` (`nix flake init -t github:grisetio/iced-t3`).
- **Library (`lib.*`)**: `defaultFeatureMarkers`, `featureMarkers`, `resolveT3Binary`, `mkT3Runtime`, `withCustomClient`, `checkRuntimeFeatures`, `secretRules`, `upstreamFacts`, `introspectRuntime`, `validateManifest`, `compileManifest`, `assertNoManifestSecrets`, `manifestSchema`, and `skillDir` (`./skills/iced-t3`).

## Security

Never put plaintext secrets, API keys, bearer tokens, `T3CODE_AUTH_TOKEN`, or `user:password@` URLs in Nix manifests, policy settings, `policy.supportUrl`, theme CSS, CLI arguments, or `server.environment`. One shared ruleset (`data/secret-rules.json`) enforces secret rejection during Nix evaluation before any file enters the world-readable `/nix/store`, and applies the same rules in Blood when scrubbing `iced-t3 freeze` output. Instead:

- Use T3 secret references (`{ provider = "1password"; reference = "op://vault/item/field"; }`) in settings that support them.
- Leave secret MCP headers and environment entries empty in Nix and populate them at runtime.
- Deliver server secrets through `environmentFile` (Linux/systemd only) as a path string outside `/nix/store` (such as `"/run/secrets/t3.env"`, never a Nix path literal) or through a credential broker at runtime.

See [SECURITY.md](SECURITY.md) for vulnerability reporting.

## Upgrading T3 Code and `#58867` tracking

To bump the upstream runtime that `iced-t3` pins, run these steps inside this repository:

```sh
nix run .#t3-bump -- --verify-downloads
just extract-catalog
just regenerate-examples
nix flake check
```

The `bump-t3.yml` workflow runs on a 6-hour safety-net schedule and supports `workflow_dispatch`. Unchanged ticks finish in a lightweight metadata probe with no Nix install or Blood compile. When a new release appears, the workflow downloads and verifies every platform tarball, regenerates `releases/upstream.facts.json` and `releases/upstream.codec.mjs` from the pinned release commit, verifies byte-reproducibility, checks whether `capabilities.serverClientSettingsSync` (`pingdotgg/t3code#58867`) changed or extraction degraded, runs `nix flake check` on `x86_64-linux`, and opens a pull request. Normal bumps auto-merge once 3-platform CI passes; `#58867` capability transitions or degraded extractions are pushed to `chore/bump-t3-held` with auto-merge disabled for manual review.

Downstream flakes that pin their own release (for example `releases/fork.json`) run `nix run --inputs-from . iced-t3#t3-bump` with `--repo` and `--output`:

```sh
nix run --inputs-from . iced-t3#t3-bump -- \
  --repo owner/t3code \
  --tag v1.2.3-fork.1 \
  --output releases/fork.json
```

Pass a custom release pin to `programs.t3.runtime.package` with `iced-t3.lib.mkT3Runtime { inherit pkgs; release = ./releases/fork.json; extraFeatures = [ "environmentTags" ]; }`, or wrap a runtime with a custom Web client bundle using `iced-t3.lib.withCustomClient { inherit pkgs runtime clientDir; }`.

## Agent skill integration

`iced-t3` ships an agent skill (`skills/iced-t3/SKILL.md`) that tells coding agents how to discover all targets and CSS hooks via `iced-t3 settings --target all --json`, run `iced-t3 check` and `iced-t3 doctor --json`, freeze UI edits and theme assets, and follow ownership and secret rules. Wire `iced-t3.packages.${system}.skill` (or `iced-t3.lib.skillDir`) into Home Manager:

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
