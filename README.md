# iced-t3

Put [T3 Code](https://t3.codes) on ice with Nix.

`iced-t3` is a declarative Nix adapter for T3 Code across Home Manager, NixOS, and nix-darwin. It requires zero patches to T3 Code, validates every declared setting against the pinned `t3` binary at build time, and reconciles writable profile files for T3 safely without overwriting user tweaks or breaking model selections.

## Why iced-t3

- **Build-time validation against the pinned binary.** `t3-oracle` runs `t3 policy settings` and `t3 policy check` during the Nix build, verifies that every `*ModelSelection` points to an enabled provider instance, and rejects plaintext secrets during evaluation before any manifest can enter `/nix/store`.
- **Sparse-save three-way reconciliation.** T3 writes `settings.json`, `desktop-settings.json`, `client-settings.json`, and `keybindings.json` at runtime, and it omits keys that match built-in defaults. `iced-t3` never symlinks immutable store paths over those files. Instead, `t3-reconcile` coordinates a profile lock, tracks previously applied forms in a ledger, and applies crash-safe two-phase commits with `O_NOFOLLOW` and regular-file checks.
- **Atomic `ModelSelection` updates.** Every `*ModelSelection` object couples `instanceId`, `model`, and `options`. `iced-t3` replaces selections atomically so a Nix update never mixes a provider from disk with a model slug or option list from another provider.
- **Cross-platform server management.** The same module configures a `launchd` agent on macOS, a `systemd` user service on Linux, or an isolated NixOS system service, plus native managed policies on NixOS and nix-darwin.
- **Upstream-first with explicit fork guards.** Stock `pingdotgg/t3code` releases (or external packages such as `numtide/llm-agents.nix`) work out of the box. Fork-only options stay opt-in behind binary checks for feature markers (`runtime.requiredFeatures` and `providers.<id>.fork.*`).

Supported systems: `aarch64-darwin`, `x86_64-linux`, and `aarch64-linux`.

## Quickstarts

Add `iced-t3` as a flake input:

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
    };
  };
}
```

### Home Manager (macOS and Linux)

Import `iced-t3.homeManagerModules.default` in your Home Manager configuration. This enables the reconciler on activation, installs the `iced-t3` CLI, and runs the T3 server via `launchd.agents` on macOS or `systemd.user.services` on Linux.

```nix
{ iced-t3, pkgs, ... }:
{
  imports = [ iced-t3.homeManagerModules.default ];

  programs.t3 = {
    enable = true;

    providers = {
      codex = {
        driver = "codex";
        binaryPath = "/usr/bin/codex";
        hiddenModels = [ "gpt-5-mini" ];
      };
      claudeAgent = {
        driver = "claudeAgent";
        binaryPath = "/usr/bin/claude";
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
        branchNamePrefix = "t3";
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

On NixOS you have two ways to run the T3 server:

1. **User service via Home Manager.** Use the Home Manager snippet above with `programs.t3.server.enable = true`. Home Manager creates `systemd.user.services.t3`, reconciles `~/.t3/userdata`, and installs the `iced-t3` CLI for that user.
2. **Isolated system service via `nixosModules.default`.** Run `services.t3` as a dedicated system user with its own `/var/lib/t3` state directory and a runtime `environmentFile` outside `/nix/store`. You can inherit the compiled manifest and server flags from a Home Manager user by setting `programs.t3.server.packageOnly = true` in Home Manager and `services.t3.fromHomeManagerUser` in NixOS.

```nix
# In your NixOS configuration:
{ iced-t3, ... }:
{
  imports = [ iced-t3.nixosModules.default ];

  # Home Manager user builds the manifest without starting a competing user service.
  home-manager.users.alice = {
    imports = [ iced-t3.homeManagerModules.default ];
    programs.t3 = {
      enable = true;
      providers.codex = {
        driver = "codex";
        binaryPath = "/run/current-system/sw/bin/codex";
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

  # Isolated system service inheriting Alice's compiled manifest and launch flags.
  services.t3 = {
    enable = true;
    createUser = true;
    fromHomeManagerUser = "alice";
    environmentFile = "/run/secrets/t3.env";

    # Optional: write /etc/t3code/policy.json from Alice's programs.t3.policy
    # (or declare services.t3.policy.settings / programs.t3.policy.settings directly).
    policy = {
      enable = true;
      fromHomeManagerUser = "alice";
    };
  };
}
```

On NixOS, `programs.t3.policy.*` is an alias for `services.t3.policy.*`. When enabled, it writes the validated managed policy to `/etc/t3code/policy.json`.

### nix-darwin

On macOS, pair `iced-t3.homeManagerModules.default` (for `launchd.agents`, user profile reconciliation, and the `iced-t3` CLI) with `iced-t3.darwinModules.default` when you want a machine-wide managed policy at `/Library/Application Support/T3Code/policy.json`.

```nix
# In your nix-darwin configuration:
{ iced-t3, ... }:
{
  imports = [ iced-t3.darwinModules.default ];

  # Option A: reuse a Home Manager user's validated programs.t3.policy.
  programs.t3.policy = {
    enable = true;
    fromHomeManagerUser = "alice";
  };

  # Option B: declare standalone policy settings directly in nix-darwin
  # (omit fromHomeManagerUser when setting local settings, limits, or supportUrl):
  # programs.t3.policy = {
  #   enable = true;
  #   organization = "Example Corp";
  #   settings = {
  #     automaticGitFetchInterval = 60000;
  #     "storageCleanup.logsAfterDays" = { locked = false; value = 14; };
  #   };
  # };
}
```

When `programs.t3.policy.enable` is later turned off on nix-darwin, `removeManagedOnDisable` (true by default) deletes `/Library/Application Support/T3Code/policy.json` only if its SHA-256 digest still matches the file installed by `iced-t3`.

## Day-to-day workflow

When `programs.t3.helpers.enable = true` (the default whenever `programs.t3.enable = true` and `reconcilerPackage != null`), Home Manager installs the unified `iced-t3` CLI. Legacy wrappers `iced-t3-diff` and `iced-t3-adopt` also remain installed for compatibility.

- **`iced-t3 settings [FILTER] [--json]`**: List every manageable T3 server setting from the pinned runtime alongside its current Nix ownership (`enforce`, `default`, `seedOnce`, or `unmanaged`) and built-in default. Pass an optional case-insensitive substring or glob `FILTER` to narrow results, or `--json` for machine-readable output.
- **`iced-t3 freeze [--target server|desktop|client|keybindings|all] [--mode default|enforce] [--format nix|json] [--include-managed]`**: Read the live writable T3 files on disk, scrub credentials, tokens, bookkeeping, and ephemeral keys, diff against T3's built-in defaults and already-managed Nix units, and print ready-to-paste Nix attrsets for both unmanaged tweaks and diverged `default` keys. Use `freeze` to pull UI tweaks into Nix.
- **`iced-t3 diff [--json]`**: Compare the compiled Nix manifest against the live profile files and ledger without modifying disk. Shows pending updates, diverged `default` units, and pending retirements.
- **`iced-t3 adopt [--operation-id <id> ... | --all]`**: Restore Nix declarations onto disk over diverged user UI edits. Pass one or more `--operation-id` values to reset specific operations, or `--all` to re-apply all diverged `default` operations. `--all` never overwrites `seedOnce` values.

Keep `freeze` and `adopt` straight: `freeze` captures live disk edits into Nix, while `adopt` overwrites diverged disk edits with what Nix already declares.

### Ownership modes

| Event | `default` | `enforce` | `seedOnce` | Unmanaged |
| --- | --- | --- | --- | --- |
| **First activation** | Writes the value if absent; preserves a pre-existing user value on disk. | Always writes the declared value. | Writes the value once if absent and never seeded before. | Untouched. |
| **User edits setting in T3 UI** | User value survives restarts and future activations; shows as diverged in `iced-t3 diff`. | Reverted to the Nix value on the next activation or server restart. | User value survives forever. | Untouched. |
| **User resets setting to built-in default in T3 UI** | Absence on disk is recognized as a deliberate reset; Nix value is not re-applied. | Reverted to the Nix value on the next activation or server restart. | Absence survives forever. | Untouched. |
| **You update the value in Nix** | Applies automatically if the user has not edited or reset it; skipped if diverged. | Always converges disk to the new value. | Ignored after the profile has already been seeded. | Untouched. |
| **You remove the setting from Nix** | Retired (removed from disk) only if disk still matches the last applied Nix form; kept if user-modified. | Retired unconditionally according to the operation's `retire` policy. | Never retired (`retire` is always `"none"`). | Untouched. |

## Option reference

### Core paths and runtime (`programs.t3.*`)

| Option | Default | Purpose |
| --- | --- | --- |
| `enable` | `false` | Enable declarative T3 Code configuration. |
| `runtime.package` | `iced-t3.packages.${system}.t3-runtime` | Pinned T3 runtime package used for validation and server execution. |
| `runtime.requiredFeatures` | `[ ]` | Binary feature names (for example `"environmentTags"`, `"elevation"`) or `{ name; markers; }` checks verified at build time. |
| `runtime.introspection` | `null` | Optional prebuilt derivation holding introspection JSON; built from `runtime.package` when `null`. |
| `reconcilerPackage` | `iced-t3.packages.${system}.t3-reconcile` | Reconciler binary applied at activation and before server startup. |
| `baseDir` | `"${homeDirectory}/.t3"` (or `"/var/lib/t3"`) | Base directory for T3 Code (`T3CODE_HOME`). |
| `stateDir` | `"${baseDir}/userdata"` | Writable profile directory holding JSON settings and themes. |
| `exportHomeEnv` | `true` | Export `T3CODE_HOME = baseDir` to the session and server environment. |
| `helpers.enable` | `enable && reconcilerPackage != null` | Install `iced-t3`, `iced-t3-diff`, and `iced-t3-adopt` (Home Manager). |
| `activation.enable` | `enable && hasReconciler && !server.packageOnly && (!server.enable \|\| hasNonServerTargets)` | Reconcile the profile during Home Manager activation. |

### Settings targets (`programs.t3.*`)

- **`settings.{enforce, default, seedOnce, leaves, setMembers}`**: Reconciles `settings.json` (`0600`). Dotted top-level keys split into path segments. Use `leaves.<key> = { value; mode ? "default"; retire ? null; }` for per-leaf object ownership, and `setMembers.<key> = { value; mode ? "default"; retire ? null; }` for array membership where user-added entries survive.
- **`desktopSettings.{enforce, default, seedOnce, leaves}`**: Reconciles `desktop-settings.json` (`0600`).
- **`clientSettings.{enforce, default, seedOnce, leaves}`**: Reconciles `client-settings.json` (`0600`).
- **`keybindings.{enforce, default, retire}`**: Reconciles `keybindings.json` (`0644`). Each rule is `{ key; command; when ? null; }`. Set either `enforce` or `default`, not both. `retire` defaults to `"removeOwnedMembers"` (or `"none"`).
- **`extraOperations`**: Raw operations appended verbatim to the manifest (see [manifest/README.md](manifest/README.md)).

### Providers, MCP servers, models, and roles

- **`providers.<id>`**: Declares `providerInstances.<id>`. Supports `driver`, `enabled` (default `true`), `displayName`, `package` or `binaryPath`, `launchArgs` (string or shell-escaped list), `homePath`, `customModels`, `hiddenModels`, `modelOrder`, `environment` (list of `{ name; value; sensitive ? false; }`), `extraConfig`, `mode` (`"enforce"` or `"default"`, default `"enforce"`), `ownership` (`"recordEntry"` or `"leaves"`, default `"recordEntry"`), `retire`, and fork-only flags `fork.sensitive` and `fork.selfTextGeneration`.
- **`providerModelPreferencesMode`**: Ownership mode for `providerModelPreferences.<id>` entries compiled from `hiddenModels` and `modelOrder` (default `"default"`).
- **`mcpServers.<name>`**: Declares `mcpServers.<name>`. Supports `enabledByDefault` (default `true`), either canonical `transport`, stdio shorthand (`command`, `args`, `env`), or HTTP shorthand (`url`, `headers`), plus `mode` (default `"enforce"`) and `retire`.
- **`models.<name>`**: Named entry in the model registry with `t3 = { instanceId; model; options ? { }; }` plus optional equivalents for other harnesses: `claude = { model; effort ? null; extra ? { }; }`, `codex = { model; reasoningEffort ? null; extra ? { }; }`, and `agy = { model; effort ? null; extra ? { }; }`.
- **`roles.<slot>`** and **`rolesMode`** (default `"default"`): Assigns models to T3's six role slots (`default`, `textGeneration`, `fallback`, `reviewGuide`, `sourceControlWriter`, `speechPostProcessing`). Each slot accepts a model name, a preference list of model names (the first whose provider instance is enabled wins), a direct `{ instanceId; model; options ? { }; }`, or `{ selection | rawSelection; mode ? null; retire ? null; allowExternalInstance ? false; }`.
- **`resolvedRoles`** (read-only): Exposes the winning selection for each slot (`{ modelName; t3; t3Options; mode; claude; codex; agy; }`, or `null` if unset) so other Home Manager modules can share one model and effort table across T3, Claude Code, Codex, and Antigravity:

```nix
let
  primary = config.programs.t3.resolvedRoles.default;
in
{
  # Example: reuse the same resolved model and effort in another module.
  # claudeModel = primary.claude.model;
  # codexEffort = primary.codex.reasoningEffort;
}
```

### Themes and migrations

- **`themes.<id>`**: Copies regular JSON theme files to `<stateDir>/themes/<id>.json` (`0644`, never symlinked). Accepts a Nix path literal, a raw theme attrset, or `{ source | settings; mode ? "enforce"; retire ? null; }`. Up to 32 themes and 2 MiB total; IDs cannot collide with T3's 14 built-in theme IDs.
- **`defaultTheme`** and **`defaultThemeMode`** (default `"default"`): Sets `defaultTheme` and a deterministic `defaultThemeSetAt` marker in `settings.json`.
- **`migrations`**: One-time profile migrations run before reconciliation (`{ id; version ? 1; target ? "serverSettings"; kind; params; }`), with `kind` in `"importLegacySeedLedger"`, `"removeKey"`, or `"removeRecordEntry"`.

### Server and managed policy

- **Home Manager (`programs.t3.server.*`)**: `enable`, `packageOnly`, `serviceName` (`"t3"`), `host` (`"127.0.0.1"`), `port` (`3773`), `tailscaleServe`, `tailscaleServePort`, `lan`, `serverOwnerDb`, `extraArgs`, `environment`, `environmentFile` (Linux/systemd only, outside `/nix/store`), `workingDirectory`, `logStdout` (`false`, so pairing tokens are not logged by default), `stdoutLogPath`, `stderrLogPath`, `keepAlive`, `runAtLoad`, `restart` (`"on-failure"`), `restartSec` (`5`), and `extraServiceConfig`.
- **Managed policy (`programs.t3.policy.*`, aliased to `services.t3.policy.*` on NixOS)**: `enable`, `runtimePackage`, `introspection`, `organization` (`"iced-t3"`), `supportUrl`, `settings` (raw JSON values default to `{ locked = true; value = ...; }`, or pass `{ locked = false; value = ...; }`), `limits`, and read-only `policyFile`. NixOS and nix-darwin also provide `fromHomeManagerUser`; nix-darwin adds `removeManagedOnDisable` (default `true`).
- **NixOS system service (`services.t3.*`)**: `enable`, `serviceName` (`"t3"`), `fromHomeManagerUser`, `runtimePackage`, `reconcilerPackage`, `compiledManifest`, `user` (`"t3"`), `group` (`"t3"`), `createUser` (`false`), `baseDir` (`"/var/lib/t3"`), `stateDir`, `host`, `port`, `tailscaleServe`, `tailscaleServePort`, `lan`, `serverOwnerDb`, `extraArgs`, `slice`, `environment`, `environmentFile`, `logStdout`, `restart`, `restartSec`, `extraServiceConfig`, and `policy.*`.

### Flake outputs

- **Packages (`packages.<system>.*`)**: `default` (`t3-runtime`), `t3-runtime`, `t3-bump`, `t3-oracle`, `t3-reconcile`, `iced-t3`, and `skill` (`$out/SKILL.md`).
- **Modules**: `homeManagerModules.{default,t3}`, `nixosModules.{default,t3}`, and `darwinModules.{default,t3}`.
- **Library (`lib.*`)**: `defaultFeatureMarkers`, `featureMarkers`, `resolveT3Binary`, `mkT3Runtime`, `checkRuntimeFeatures`, `introspectRuntime`, `validateManifest`, `compileManifest`, `assertNoManifestSecrets`, `manifestSchema`, and `skillDir` (`./skills/iced-t3`).

### Security

Never put plaintext secrets, API keys, bearer tokens, `T3CODE_AUTH_TOKEN`, or `user:password@` URLs in Nix manifests, policy settings, or `server.environment`. `iced-t3` rejects secret values during Nix evaluation before any file is written to the world-readable `/nix/store`. Instead:

- Use T3 secret references (`{ provider = "1password"; reference = "op://vault/item/field"; }`) in settings that support them.
- Leave secret MCP headers and environment entries empty in Nix and populate them at runtime.
- Deliver server secrets through a runtime file path string outside `/nix/store` via `environmentFile` (such as `"/run/secrets/t3.env"`, never a Nix path literal) or through a runtime credential broker.

## Upgrading T3 Code

Update the pinned upstream runtime in `releases/upstream.json` and run the build-time checks:

```sh
nix run .#t3-bump
nix flake check
```

Useful `t3-bump` options:

- Check in CI whether `releases/upstream.json` is stale without writing: `nix run .#t3-bump -- --check`
- Download and hash every platform tarball instead of trusting digests from the GitHub API: `nix run .#t3-bump -- --verify-downloads`
- Pin a specific upstream tag or a fork release:

```sh
nix run .#t3-bump -- \
  --repo owner/t3code \
  --tag v0.1.16-fork.42 \
  --output releases/fork.json
```

Pass a custom release pin to `programs.t3.runtime.package` with `iced-t3.lib.mkT3Runtime { inherit pkgs; release = ./releases/fork.json; extraFeatures = [ "environmentTags" ]; }`.

During `nix flake check`, `t3-oracle` introspects the new `t3` binary (`t3 policy settings`) and validates every declared setting (`t3 policy check`) plus all provider and role references. New T3 settings work immediately without module changes, while renamed or removed keys fail the build with the exact offending `programs.t3.*` option path.

## Agent skill integration

`iced-t3` ships a compact agent skill (`skills/iced-t3/SKILL.md`) that teaches coding agents how to inspect settings, freeze UI edits into Nix, diagnose drift, and respect ownership and secret rules. Wire `iced-t3.packages.${system}.skill` (or `iced-t3.lib.skillDir`) into your Home Manager configuration:

```nix
{ iced-t3, pkgs, ... }:
let
  # Either the built package ($out/SKILL.md) or iced-t3.lib.skillDir works here.
  icedT3Skill = iced-t3.packages.${pkgs.stdenv.hostPlatform.system}.skill;
in
{
  home.file = {
    ".claude/skills/iced-t3".source = icedT3Skill;
    ".codex/skills/iced-t3".source = icedT3Skill;
    ".gemini/antigravity/skills/iced-t3".source = icedT3Skill;
  };
}
```
