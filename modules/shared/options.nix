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
  compilerLib = import ./compiler.nix { inherit lib pkgs; };

  modeType = types.enum [
    "enforce"
    "default"
    "seedOnce"
  ];

  shorthandType =
    name: description: check:
    types.mkOptionType {
      inherit name description check;
      merge = lib.options.mergeEqualOption;
    };

  hasOnlyKeys = allowed: v: all (k: builtins.elem k allowed) (attrNames v);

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

  entryValueType = types.either types.str (
    types.submodule {
      options = {
        provider = mkOption {
          type = types.nonEmptyStr;
          description = "T3 secret provider id.";
        };
        reference = mkOption {
          type = types.nonEmptyStr;
          description = "Secret reference resolved by T3 at runtime.";
        };
      };
    }
  );

  envEntrySubmodule = types.submodule {
    options = {
      name = mkOption {
        type = types.str;
        description = "Variable or header name.";
      };
      value = mkOption {
        type = entryValueType;
        description = "Non-secret value or a reference resolved at runtime.";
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
        type = types.nullOr (types.either (types.attrsOf entryValueType) (types.listOf envEntrySubmodule));
        default = null;
        description = "Stdio shorthand: environment. Secret-looking names must have empty values.";
      };
      url = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "HTTP shorthand: server URL.";
      };
      headers = mkOption {
        type = types.nullOr (types.either (types.attrsOf entryValueType) (types.listOf envEntrySubmodule));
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
      css = mkOption {
        type = types.nullOr types.lines;
        default = null;
        description = "Local CSS to add to this theme instead of cssFile or embedded CSS.";
      };
      cssFile = mkOption {
        type = types.nullOr types.path;
        default = null;
        description = "File containing local CSS for this theme.";
      };
      background = mkOption {
        type = types.nullOr types.path;
        default = null;
        description = "Background image (WebP, PNG or JPEG), at most 16 MiB.";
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
    "css"
    "cssFile"
    "background"
    "mode"
    "retire"
  ];

  isStructuredTheme =
    v:
    isAttrs v
    && !(lib.isDerivation v)
    && (v ? source || v ? settings || (v != { } && hasOnlyKeys themeSubmoduleKeys v));

  themeEntryType =
    types.coercedTo
      (shorthandType "t3ThemeShorthand" "theme JSON path or raw theme attrset" (
        v: isPath v || isString v || lib.isDerivation v || (isAttrs v && !(isStructuredTheme v))
      ))
      (v: if isAttrs v && !(lib.isDerivation v) then { settings = v; } else { source = v; })
      themeSubmodule;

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
          "reconcileDenseDefaults"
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
    desktop = {
      enable = lib.mkEnableOption "T3 Desktop reconciliation with deferral while Desktop is open";
      allowUnknownClientKeys = mkOption {
        type = types.bool;
        default = false;
        description = "Allow client settings not present in the selected runtime's catalog.";
      };
      customFrontend.directory = mkOption {
        type = types.nullOr (types.either types.path types.str);
        default = null;
        description = "Local Desktop frontend directory containing index.html. Managed in default mode only.";
      };
      lockPath = mkOption {
        type = types.str;
        internal = true;
        readOnly = true;
        default =
          let
            home = config.home.homeDirectory;
            xdg = config.home.sessionVariables.XDG_CONFIG_HOME or (config.xdg.configHome or "${home}/.config");
            root =
              if pkgs.stdenv.hostPlatform.isDarwin then
                "${home}/Library/Application Support"
              else if xdg == "" then
                "${home}/.config"
              else
                xdg;
          in
          "${root}/t3code-v2/SingletonLock";
      };
    };
    allowServerOnlyClientSettings = mkOption {
      type = types.bool;
      default = false;
      description = "Allow writing Desktop and client files even when only the server is enabled. This does not enable Web sync.";
    };
    desktopSettings = settingsOptions {
      file = "desktop-settings.json";
      withSetMembers = false;
    };
    clientSettings =
      settingsOptions {
        file = "client-settings.json";
        withSetMembers = false;
      }
      // {
        migrateDenseDefaults = mkOption {
          type = types.bool;
          default =
            cfg.clientSettings.default != { }
            || lib.any (e: e.mode == "default") (lib.attrValues cfg.clientSettings.leaves)
            || lib.any (
              op: (op.target or null) == "clientSettings" && (op.mode or null) == "default"
            ) cfg.extraOperations;
          defaultText = lib.literalMD "true when a client setting is managed in default mode";
          description = "Once, treat previously tracked built-in client defaults as unset. Disable to preserve deliberate resets made before upgrading.";
        };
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
        (`{ name; appearance; ... }`), or a structured theme with source or settings,
        optional css or cssFile, background, mode and retire.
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

    defaultAppearance = mkOption {
      type = types.nullOr (
        types.enum [
          "light"
          "dark"
          "system"
        ]
      );
      default = null;
      description = "Server-seeded appearance for T3 clients.";
    };
    defaultAppearanceMode = mkOption {
      type = modeType;
      default = "default";
      description = "Ownership mode for defaultAppearance and its timestamp.";
    };
    defaultSidebarRowLayout = mkOption {
      type = types.nullOr (types.attrsOf (types.listOf types.str));
      default = null;
      description = "Server-seeded sidebar layout by row. An empty object requests the stock layout.";
    };
    defaultSidebarRowLayoutMode = mkOption {
      type = modeType;
      default = "default";
      description = "Ownership mode for defaultSidebarRowLayout and its timestamp.";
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
