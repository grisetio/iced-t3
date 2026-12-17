# Shared `programs.t3` option tree for the Home Manager, NixOS, and
# nix-darwin modules.
#
# Declarations only. The platform modules own every definition of the
# read-only outputs (resolvedRoles, rawManifest, compiledManifest,
# wrapperPackage, policyFile, policy.policyFile, serverSpec,
# sensitiveInstances, selfTextGenerationInstances, effectiveRequiredFeatures)
# and the compiler's assertions, using ./compiler.nix and ./policy.nix.
{
  self,
  runtimeLib,
  oracleLib,
}:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  inherit (lib) mkOption types literalExpression;
  inherit (builtins)
    all
    attrNames
    isAttrs
    isList
    isPath
    isString
    ;

  cfg = config.programs.t3;
  system = pkgs.stdenv.hostPlatform.system;

  jsonFormat = pkgs.formats.json { };
  jsonValue = jsonFormat.type;
  jsonObject = types.attrsOf jsonValue;

  policyLib = import ./policy.nix { inherit runtimeLib oracleLib; };
  # Only for the role slot -> setting key table; nothing is compiled here.
  compilerLib = import ./compiler.nix { inherit lib pkgs oracleLib; };

  modeType = types.enum [
    "enforce"
    "default"
    "seedOnce"
  ];

  # A plain (non-coercing) option type used as the source side of
  # `types.coercedTo`; only `check` and `description` are consulted.
  shorthandType =
    name: description: check:
    types.mkOptionType {
      inherit name description check;
      merge = lib.options.mergeEqualOption;
    };

  hasOnlyKeys = allowed: v: all (k: builtins.elem k allowed) (attrNames v);

  # -- Freeform settings -----------------------------------------------------

  leafSubmodule = types.submodule {
    options = {
      value = mkOption {
        type = jsonObject;
        description = "Object whose leaves are reconciled independently.";
      };
      mode = mkOption {
        type = modeType;
        default = "default";
        description = "Ownership mode for every leaf.";
      };
      retire = mkOption {
        type = types.nullOr (
          types.enum [
            "none"
            "removeKey"
          ]
        );
        default = null;
        description = "Action for leaves removed from the declaration. Null: `removeKey`, or `none` for `seedOnce`.";
      };
    };
  };

  setMembersSubmodule = types.submodule {
    options = {
      value = mkOption {
        type = types.listOf jsonValue;
        description = "Members owned in the array setting; user-added members are preserved.";
      };
      mode = mkOption {
        type = modeType;
        default = "default";
        description = "Ownership mode.";
      };
      retire = mkOption {
        type = types.nullOr (
          types.enum [
            "none"
            "removeOwnedMembers"
            "removeKey"
          ]
        );
        default = null;
        description = "Action when retired. Null: `removeOwnedMembers`, or `none` for `seedOnce`.";
      };
    };
  };

  settingsOptions =
    {
      file,
      withSetMembers,
    }:
    {
      enforce = mkOption {
        type = jsonObject;
        default = { };
        description = "Settings in `${file}` that always converge to the declared value. Dotted top-level keys are split into path segments.";
      };
      default = mkOption {
        type = jsonObject;
        default = { };
        description = "Settings in `${file}` applied until the user changes them in T3.";
      };
      seedOnce = mkOption {
        type = jsonObject;
        default = { };
        description = "Settings in `${file}` written once on a fresh profile and never touched again.";
      };
      leaves = mkOption {
        type = types.attrsOf leafSubmodule;
        default = { };
        description = "Object settings in `${file}` reconciled leaf by leaf.";
      };
    }
    // lib.optionalAttrs withSetMembers {
      setMembers = mkOption {
        type = types.attrsOf setMembersSubmodule;
        default = { };
        description = "Array settings in `${file}` whose declared members are owned individually.";
      };
    };

  # -- Keybindings -----------------------------------------------------------

  keybindingRuleSubmodule = types.submodule {
    options = {
      key = mkOption {
        type = types.str;
        description = "Shortcut, for example `mod+k`.";
      };
      command = mkOption {
        type = types.str;
        description = "T3 command id.";
      };
      when = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Optional context clause.";
      };
    };
  };

  # -- Providers and MCP servers ---------------------------------------------

  envEntrySubmodule = types.submodule {
    options = {
      name = mkOption {
        type = types.str;
        description = "Variable or header name.";
      };
      value = mkOption {
        type = types.str;
        description = "Value. Secrets must stay empty here and be filled in at runtime.";
      };
      sensitive = mkOption {
        type = types.bool;
        default = false;
        description = "Whether T3 treats the value as a secret.";
      };
    };
  };

  providerSubmodule = types.submodule (
    { name, ... }:
    {
      options = {
        driver = mkOption {
          type = types.str;
          description = "T3 driver for this provider instance, for example `codex` or `claudeAgent`.";
        };
        enabled = mkOption {
          type = types.bool;
          default = true;
          description = "Whether the instance is enabled.";
        };
        displayName = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "Display name shown in T3.";
        };
        package = mkOption {
          type = types.nullOr types.package;
          default = null;
          description = "Package whose main program becomes `config.binaryPath`. Mutually exclusive with `binaryPath`.";
        };
        binaryPath = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "Provider CLI path (`config.binaryPath`).";
        };
        launchArgs = mkOption {
          type = types.nullOr (types.either types.str (types.listOf types.str));
          default = null;
          description = "Extra CLI arguments (`config.launchArgs`). A list is shell-escaped into one string.";
        };
        homePath = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "Provider home directory (`config.homePath`).";
        };
        customModels = mkOption {
          type = types.listOf (types.either types.str jsonObject);
          default = [ ];
          description = "Custom model slugs or model objects (`config.customModels`).";
        };
        hiddenModels = mkOption {
          type = types.listOf types.str;
          default = [ ];
          description = "Models hidden in the picker (compiled into `providerModelPreferences.${name}`).";
        };
        modelOrder = mkOption {
          type = types.listOf types.str;
          default = [ ];
          description = "Model order in the picker (compiled into `providerModelPreferences.${name}`).";
        };
        environment = mkOption {
          type = types.listOf envEntrySubmodule;
          default = [ ];
          description = "Environment entries for the provider process. Secret-looking names must have empty values.";
        };
        extraConfig = mkOption {
          type = jsonObject;
          default = { };
          description = "Additional `config` keys. Must not repeat the typed options.";
        };
        mode = mkOption {
          type = types.enum [
            "enforce"
            "default"
          ];
          default = "enforce";
          description = "Ownership mode for the instance entry.";
        };
        ownership = mkOption {
          type = types.enum [
            "recordEntry"
            "leaves"
          ];
          default = "recordEntry";
          description = "Own the whole entry, or only the declared leaves (user-added keys survive).";
        };
        retire = mkOption {
          type = types.nullOr (
            types.enum [
              "none"
              "removeKey"
              "removeEntryIfOwned"
            ]
          );
          default = null;
          description = "Action when the instance is removed. Null: `removeEntryIfOwned` for `recordEntry`, `none` for `leaves`.";
        };
        fork = {
          sensitive = mkOption {
            type = types.bool;
            default = false;
            description = "Fork-only: mark `${name}` as a sensitive provider instance. Requires the `sensitiveProviderInstances` runtime feature.";
          };
          selfTextGeneration = mkOption {
            type = types.bool;
            default = false;
            description = "Fork-only: let `${name}` generate its own text. Requires the `selfTextGeneration` runtime feature.";
          };
        };
      };
    }
  );

  mcpServerSubmodule = types.submodule {
    options = {
      enabledByDefault = mkOption {
        type = types.bool;
        default = true;
        description = "The server's `enabled` flag.";
      };
      transport = mkOption {
        type = types.nullOr jsonObject;
        default = null;
        description = "Canonical T3 transport object. Mutually exclusive with the shorthand options.";
      };
      command = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Stdio shorthand: command to run.";
      };
      args = mkOption {
        type = types.nullOr (types.listOf types.str);
        default = null;
        description = "Stdio shorthand: arguments.";
      };
      env = mkOption {
        type = types.nullOr (types.either (types.attrsOf types.str) (types.listOf envEntrySubmodule));
        default = null;
        description = "Stdio shorthand: environment. Secret-looking names must have empty values.";
      };
      url = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "HTTP shorthand: server URL.";
      };
      headers = mkOption {
        type = types.nullOr (types.either (types.attrsOf types.str) (types.listOf envEntrySubmodule));
        default = null;
        description = "HTTP shorthand: headers. Credential headers must have empty values.";
      };
      mode = mkOption {
        type = modeType;
        default = "enforce";
        description = "Ownership mode for the server entry.";
      };
      retire = mkOption {
        type = types.nullOr (
          types.enum [
            "none"
            "removeEntryIfOwned"
            "removeKey"
          ]
        );
        default = null;
        description = "Action when removed. Null: `removeEntryIfOwned`, or `none` for `seedOnce`.";
      };
    };
  };

  # -- Themes ----------------------------------------------------------------

  themeSubmodule = types.submodule {
    options = {
      source = mkOption {
        type = types.nullOr types.path;
        default = null;
        description = "Theme JSON file (a Nix path literal).";
      };
      settings = mkOption {
        type = types.nullOr jsonObject;
        default = null;
        description = "Theme JSON as a Nix attrset.";
      };
      mode = mkOption {
        type = modeType;
        default = "enforce";
        description = "Ownership mode for the theme file.";
      };
      retire = mkOption {
        type = types.nullOr (
          types.enum [
            "none"
            "removeFile"
          ]
        );
        default = null;
        description = "Action when removed. Null: `removeFile`, or `none` for `seedOnce`.";
      };
    };
  };

  themeSubmoduleKeys = [
    "source"
    "settings"
    "mode"
    "retire"
  ];

  isStructuredTheme =
    v:
    isAttrs v
    && !(lib.isDerivation v)
    && (v ? source || v ? settings || (v != { } && hasOnlyKeys themeSubmoduleKeys v));

  # path / string / package -> { source }; raw theme JSON -> { settings }.
  # Attrsets with `source` or `settings` are already structured.
  themeEntryType =
    types.coercedTo
      (shorthandType "t3ThemeShorthand" "theme JSON path or raw theme attrset" (
        v: isPath v || isString v || lib.isDerivation v || (isAttrs v && !(isStructuredTheme v))
      ))
      (v: if isAttrs v && !(lib.isDerivation v) then { settings = v; } else { source = v; })
      themeSubmodule;

  # -- Models and roles ------------------------------------------------------

  modelOptionsType = types.attrsOf (types.either types.str types.bool);

  rawSelectionSubmodule = types.submodule {
    options = {
      instanceId = mkOption {
        type = types.str;
        description = "Provider instance id.";
      };
      model = mkOption {
        type = types.str;
        description = "Model slug.";
      };
      options = mkOption {
        type = modelOptionsType;
        default = { };
        description = "Model options (non-empty strings or booleans), emitted sorted by id.";
      };
    };
  };

  roleSpecSubmodule = types.submodule {
    options = {
      selection = mkOption {
        type = types.nullOr (types.coercedTo types.str (s: [ s ]) (types.listOf types.str));
        default = null;
        description = "Preference list of `programs.t3.models` names; the first with a usable instance wins.";
      };
      rawSelection = mkOption {
        type = types.nullOr rawSelectionSubmodule;
        default = null;
        description = "A direct model selection, bypassing `programs.t3.models`.";
      };
      mode = mkOption {
        type = types.nullOr modeType;
        default = null;
        description = "Ownership mode. Null: `programs.t3.rolesMode`.";
      };
      retire = mkOption {
        type = types.nullOr (
          types.enum [
            "none"
            "removeKey"
          ]
        );
        default = null;
        description = "Action when removed. Null: `removeKey`, or `none` for `seedOnce`.";
      };
      allowExternalInstance = mkOption {
        type = types.bool;
        default = false;
        description = "Allow an instance that is not declared in Nix (it still must not be declared disabled).";
      };
    };
  };

  roleFlags = [
    "mode"
    "retire"
    "allowExternalInstance"
  ];
  isRawRoleShorthand =
    v:
    v ? instanceId
    && v ? model
    && hasOnlyKeys (
      [
        "instanceId"
        "model"
        "options"
      ]
      ++ roleFlags
    ) v;
  isSelectionRoleShorthand =
    v:
    v ? selection
    && hasOnlyKeys ([ "selection" ] ++ roleFlags) v
    && (isString v.selection || (isAttrs v.selection && !(v.selection ? _type)));

  # Key-discriminated coercion into roleSpecSubmodule:
  #   "name"                       -> { selection = [ "name" ]; }
  #   [ "a" "b" ]                  -> { selection = [ "a" "b" ]; }
  #   { instanceId; model; ... }   -> { rawSelection = { ... }; ... }
  #   { selection = str|{instanceId; model; ...}; ... }
  # Module wrappers (e.g. `lib.mkDefault`, `lib.mkIf`, which carry `_type`) and
  # lists on `selection` pass straight through to `roleSpecSubmodule`.
  roleEntryType =
    types.coercedTo
      (shorthandType "t3RoleShorthand" "model name, list of model names, or selection attrset" (
        v:
        isString v
        || (isList v && all isString v)
        || (isAttrs v && !(v ? _type) && (isRawRoleShorthand v || isSelectionRoleShorthand v))
      ))
      (
        v:
        let
          flags = lib.filterAttrs (n: _: builtins.elem n roleFlags) v;
        in
        if isString v then
          { selection = [ v ]; }
        else if isList v then
          { selection = v; }
        else if v ? selection then
          flags
          // (
            if isString v.selection then
              { selection = [ v.selection ]; }
            else if isAttrs v.selection && !(v.selection ? _type) then
              { rawSelection = v.selection; }
            else
              { inherit (v) selection; }
          )
        else
          flags
          // {
            rawSelection = {
              inherit (v) instanceId model;
              options = v.options or { };
            };
          }
      )
      roleSpecSubmodule;

  roleSlots = attrNames compilerLib.roleSettingKeys;

  modelSubmodule = types.submodule {
    options = {
      t3 = mkOption {
        description = "T3 model selection for this model.";
        type = types.submodule {
          options = {
            instanceId = mkOption {
              type = types.str;
              description = "Provider instance id.";
            };
            model = mkOption {
              type = types.str;
              description = "Model slug.";
            };
            options = mkOption {
              type = modelOptionsType;
              default = { };
              description = "Model options (non-empty strings or booleans).";
            };
          };
        };
      };
      claude = mkOption {
        type = types.nullOr (
          types.submodule {
            options = {
              model = mkOption {
                type = types.str;
                description = "Claude model name.";
              };
              effort = mkOption {
                type = types.nullOr types.str;
                default = null;
                description = "Effort level.";
              };
              extra = mkOption {
                type = jsonObject;
                default = { };
                description = "Extra Claude settings.";
              };
            };
          }
        );
        default = null;
        description = "Equivalent Claude Code settings, exposed through `resolvedRoles`.";
      };
      codex = mkOption {
        type = types.nullOr (
          types.submodule {
            options = {
              model = mkOption {
                type = types.str;
                description = "Codex model name.";
              };
              reasoningEffort = mkOption {
                type = types.nullOr types.str;
                default = null;
                description = "Reasoning effort.";
              };
              extra = mkOption {
                type = jsonObject;
                default = { };
                description = "Extra Codex settings.";
              };
            };
          }
        );
        default = null;
        description = "Equivalent Codex settings, exposed through `resolvedRoles`.";
      };
      agy = mkOption {
        type = types.nullOr (
          types.submodule {
            options = {
              model = mkOption {
                type = types.str;
                description = "Antigravity model name.";
              };
              effort = mkOption {
                type = types.nullOr types.str;
                default = null;
                description = "Effort level.";
              };
              extra = mkOption {
                type = jsonObject;
                default = { };
                description = "Extra Antigravity settings.";
              };
            };
          }
        );
        default = null;
        description = "Equivalent Antigravity settings, exposed through `resolvedRoles`.";
      };
    };
  };

  migrationSubmodule = types.submodule {
    options = {
      id = mkOption {
        type = types.str;
        description = "Migration id; `(id, version)` runs at most once per profile.";
      };
      version = mkOption {
        type = types.ints.positive;
        default = 1;
        description = "Migration version.";
      };
      target = mkOption {
        type = types.str;
        default = "serverSettings";
        description = "Manifest target id.";
      };
      kind = mkOption {
        type = types.enum [
          "importLegacySeedLedger"
          "removeKey"
          "removeRecordEntry"
        ];
        description = "Migration kind.";
      };
      params = mkOption {
        type = jsonObject;
        description = "Kind-specific parameters (see manifest/README.md).";
      };
    };
  };

  readOnlyOption =
    type: description:
    mkOption {
      inherit type description;
      readOnly = true;
    };
in
{
  options.programs.t3 = {
    enable = lib.mkEnableOption "declarative T3 Code configuration";

    runtime = {
      package = mkOption {
        type = types.package;
        default = self.packages.${system}.t3-runtime;
        defaultText = literalExpression "iced-t3.packages.\${system}.t3-runtime";
        description = "T3 runtime used to validate and run the configuration.";
      };
      requiredFeatures = mkOption {
        type = types.listOf (
          types.either types.str (
            types.submodule {
              options = {
                name = mkOption {
                  type = types.str;
                  description = "Feature name.";
                };
                markers = mkOption {
                  type = types.listOf types.str;
                  description = "Byte strings that prove the feature exists in the runtime.";
                };
              };
            }
          )
        );
        default = [ ];
        description = "Runtime features to verify at build time, by name or as `{ name; markers; }`.";
      };
      introspection = mkOption {
        type = types.nullOr types.package;
        default = null;
        description = "Prebuilt introspection JSON for the runtime. Built from the runtime when null.";
      };
    };

    reconcilerPackage = mkOption {
      type = types.nullOr types.package;
      default = (self.packages.${system} or { }).t3-reconcile or null;
      defaultText = literalExpression "iced-t3.packages.\${system}.t3-reconcile or null";
      description = "The reconciler that applies the compiled manifest.";
    };

    baseDir = mkOption {
      type = types.str;
      default =
        if config ? home && config.home ? homeDirectory then
          "${config.home.homeDirectory}/.t3"
        else
          "/var/lib/t3";
      defaultText = literalExpression ''"''${config.home.homeDirectory}/.t3" or "/var/lib/t3"'';
      description = "T3 base directory.";
    };

    stateDir = mkOption {
      type = types.str;
      default = "${cfg.baseDir}/userdata";
      defaultText = literalExpression ''"''${config.programs.t3.baseDir}/userdata"'';
      description = "T3 user data directory holding the managed JSON files.";
    };

    exportHomeEnv = mkOption {
      type = types.bool;
      default = true;
      description = "Export the T3 home directory to the session environment.";
    };

    settings = settingsOptions {
      file = "settings.json";
      withSetMembers = true;
    };
    desktopSettings = settingsOptions {
      file = "desktop-settings.json";
      withSetMembers = false;
    };
    clientSettings = settingsOptions {
      file = "client-settings.json";
      withSetMembers = false;
    };

    keybindings = {
      enforce = mkOption {
        type = types.listOf keybindingRuleSubmodule;
        default = [ ];
        description = "Keybinding rules that are always present.";
      };
      default = mkOption {
        type = types.listOf keybindingRuleSubmodule;
        default = [ ];
        description = "Keybinding rules added until the user changes them.";
      };
      retire = mkOption {
        type = types.enum [
          "removeOwnedMembers"
          "none"
        ];
        default = "removeOwnedMembers";
        description = "What happens to rules this module added once they are no longer declared.";
      };
    };

    extraOperations = mkOption {
      type = types.listOf jsonObject;
      default = [ ];
      description = "Raw manifest operations appended verbatim (see manifest/README.md).";
    };

    providers = mkOption {
      type = types.attrsOf providerSubmodule;
      default = { };
      description = "T3 provider instances (`providerInstances.<id>`).";
    };

    providerModelPreferencesMode = mkOption {
      type = modeType;
      default = "default";
      description = "Ownership mode for each managed `providerModelPreferences.<id>` entry.";
    };

    mcpServers = mkOption {
      type = types.attrsOf mcpServerSubmodule;
      default = { };
      description = "MCP servers (`mcpServers.<name>`).";
    };

    themes = mkOption {
      type = types.attrsOf themeEntryType;
      default = { };
      description = ''
        Custom themes. Each entry is a theme JSON path, a raw theme attrset
        (`{ name; appearance; ... }`), or `{ source | settings; mode; retire; }`.
      '';
    };

    defaultTheme = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Default theme id (built-in or declared in `themes`).";
    };

    defaultThemeMode = mkOption {
      type = modeType;
      default = "default";
      description = "Ownership mode for `defaultTheme`.";
    };

    migrations = mkOption {
      type = types.listOf migrationSubmodule;
      default = [ ];
      description = "One-time profile migrations run before reconciliation.";
    };

    models = mkOption {
      type = types.attrsOf modelSubmodule;
      default = { };
      description = "Named models referenced by `roles`.";
    };

    rolesMode = mkOption {
      type = modeType;
      default = "default";
      description = "Default ownership mode for role model selections.";
    };

    roles = mkOption {
      type = types.submodule {
        options = lib.genAttrs roleSlots (
          slot:
          mkOption {
            type = types.nullOr roleEntryType;
            default = null;
            description = "Model for the `${compilerLib.roleSettingKeys.${slot}}` setting.";
          }
        );
      };
      default = { };
      description = "Role model selections, each a model name, a preference list, or a selection attrset.";
    };

    policy = policyLib.mkPolicyOptions {
      inherit lib pkgs;
      defaultRuntimePackage = cfg.runtime.package;
      allowFromHomeManagerUser = false;
    };

    resolvedRoles = readOnlyOption types.attrs "Resolved role selections keyed by slot (null for unset slots).";
    rawManifest = readOnlyOption types.attrs "Raw reconciler manifest compiled from this configuration.";
    compiledManifest = readOnlyOption (types.nullOr types.package) "Manifest validated and compiled by t3-oracle, or null when disabled.";
    wrapperPackage = readOnlyOption (types.nullOr types.package) "T3 wrapper that reconciles before starting (set by the platform module).";
    policyFile = readOnlyOption (types.nullOr types.package) "Validated managed policy file, or null.";
    serverSpec = readOnlyOption types.attrs "Server process specification (set by the platform module).";
    sensitiveInstances = readOnlyOption (types.listOf types.str) "Enabled provider instances marked `fork.sensitive`.";
    selfTextGenerationInstances = readOnlyOption (types.listOf types.str) "Enabled provider instances marked `fork.selfTextGeneration`.";
    effectiveRequiredFeatures = readOnlyOption (types.listOf types.anything) "Runtime features verified for this configuration.";
  };
}
