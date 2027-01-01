{
  self,
  pkgs,
  nixpkgs,
  runtimeLib,
  h,
}:
let
  inherit (pkgs) lib;
  linuxPkgs = nixpkgs.legacyPackages.x86_64-linux;
  darwinPkgs = nixpkgs.legacyPackages.aarch64-darwin;

  enabled = modules: h.mkHome pkgs ([ { programs.t3.enable = true; } ] ++ modules);
  t3With = settings: enabled [ { programs.t3 = settings; } ];

  upstreamSync = self.lib.upstreamFacts.capabilities.serverClientSettingsSync;
  upstreamFeatures = lib.optional upstreamSync "serverClientSettingsSync";

  minimal = h.mkHome pkgs [
    {
      programs.t3 = {
        enable = true;
        reconcilerPackage = null;
        settings.default.automaticGitFetchInterval = 30000;
        settings.enforce.branchNamePrefix = "t3";
      };
    }
  ];
  minimalT3 = minimal.programs.t3;

  disabled = h.mkHome pkgs [ { programs.t3.enable = false; } ];
  disabledT3 = disabled.programs.t3;

  nordFrost = ./fixtures/nord-frost.json;
  auroraTheme = {
    name = "Aurora";
    appearance = "dark";
    canvas = "#0b1021";
    accent = "#7ee787";
  };

  models = {
    neon = {
      t3 = {
        instanceId = "antigravity";
        model = "gemini-neon";
      };
      agy = {
        model = "gemini-neon";
        effort = "high";
      };
    };
    opus = {
      t3 = {
        instanceId = "claudeAgent";
        model = "claude-opus-4-6";
        options = {
          thinking = true;
          effort = "high";
        };
      };
      claude = {
        model = "opus";
        effort = "high";
      };
      codex = {
        model = "gpt-6-luna";
        reasoningEffort = "high";
      };
      agy = {
        model = "gemini-neon";
      };
    };
    astra = {
      t3 = {
        instanceId = "codex";
        model = "gpt-6-luna";
        options.reasoningEffort = "medium";
      };
      codex = {
        model = "gpt-6-luna";
        reasoningEffort = "medium";
      };
    };
  };

  fullModule =
    { pkgs, lib, ... }:
    let
      isDarwin = pkgs.stdenv.hostPlatform.isDarwin;
    in
    {
      programs.t3 = {
        enable = true;
        reconcilerPackage = pkgs.writeShellScriptBin "t3-reconcile" "exit 0";

        providers = {
          codex = {
            driver = "codex";
            package = pkgs.writeShellScriptBin "codex" "exit 0";
            launchArgs = [
              "--flag"
              "two words"
            ];
            hiddenModels = [ "gpt-old" ];
            modelOrder = [ "gpt-6-luna" ];
            ownership = "recordEntry";
          };
          claudeAgent = {
            driver = "claudeAgent";
            binaryPath = "/usr/bin/claude";
            homePath = "~/.claude";
            customModels = [ "custom-a" ];
            modelOrder = [ "custom-a" ];
            ownership = "leaves";
            mode = "default";
          };
          antigravity = {
            driver = "antigravity";
            enabled = false;
          };
        };

        inherit models;
        roles = {
          default = [
            "neon"
            "opus"
          ];
          textGeneration = {
            selection = "astra";
            mode = "enforce";
          };
          fallback = {
            instanceId = "codex";
            model = "gpt-6-luna";
            options.reasoningEffort = "low";
          };
        };

        mcpServers = {
          canonical-stdio.transport = {
            type = "stdio";
            command = "npx";
            args = [
              "-y"
              "@modelcontextprotocol/server-github"
            ];
            env = [
              {
                name = "LOG_LEVEL";
                value = "debug";
              }
            ];
          };
          short-stdio = {
            command = "uvx";
            args = [ "mcp-server-git" ];
            env.GIT_DIR = "/srv/repo";
          };
          canonical-http.transport = {
            type = "http";
            url = "https://mcp.example.com/canonical";
            headers = [ ];
          };
          short-http = {
            url = "https://mcp.example.com/short";
            headers."X-Trace" = "1";
          };
          transport-short.transport.command = "npx";
        };

        themes = {
          aurora = auroraTheme;
          nord-frost = nordFrost;
        };
        defaultTheme = "nord-frost";

        desktop.enable = true;

        settings = {
          default.automaticGitFetchInterval = 30000;
          enforce.branchNamePrefix = "t3";
          seedOnce.sidebarAutoSettleAfterDays = 14;
          leaves.storageCleanup.value = {
            logsAfterDays = 14;
            worktreeOnMerge = false;
          };
          setMembers.disabledSkills.value = [ "example-skill" ];
        };
        desktopSettings.default.updateChannel = "latest";
        clientSettings.default.timestampFormat = "24-hour";
        keybindings.default = [
          {
            key = "mod+k";
            command = "commandPalette.toggle";
          }
          {
            key = "mod+shift+k";
            command = "commandPalette.toggle";
            when = "!terminalFocus";
          }
        ];
        migrations = [
          {
            id = "import-legacy-nix-defaults";
            kind = "importLegacySeedLedger";
            params = {
              legacyRelativePath = ".nix-defaults-seeded.json";
              deleteAfterImport = false;
            };
          }
          {
            id = "drop-dead-setting";
            version = 2;
            kind = "removeKey";
            params.path = [ "codexAccountUsageEnabled" ];
          }
        ];

        server = {
          enable = true;
          port = 4888;
          tailscaleServe = true;
          tailscaleServePort = 8443;
          environment.T3_LOG_LEVEL = "info";
          environmentFile = lib.mkIf (!isDarwin) "/run/secrets/t3.env";
        };
      };
    };

  fullNative = h.mkHome pkgs [ fullModule ];
  fullLinux = h.mkHome linuxPkgs [ fullModule ];
  fullDarwin = h.mkHome darwinPkgs [ fullModule ];
  packageOnlyModule = {
    programs.t3.server.packageOnly = true;
  };
  packageOnlyLinux = h.mkHome linuxPkgs [
    fullModule
    packageOnlyModule
  ];
  packageOnlyDarwin = h.mkHome darwinPkgs [
    fullModule
    packageOnlyModule
  ];
  themeVariant = h.mkHome pkgs [
    fullModule
    {
      programs.t3.themes.nord-frost = lib.mkForce {
        name = "Nord Frost";
        appearance = "dark";
        colors.background = "#3b4252";
      };
    }
  ];

  themeDepHash = cfg: (h.findOp cfg.programs.t3.rawManifest [ "defaultTheme" ]).dependencyHash;

  crossSystems = map (p: p.stdenv.hostPlatform.system) [
    linuxPkgs
    darwinPkgs
  ];

  fullChecks =
    label: cfg:
    let
      t3 = cfg.programs.t3;
      raw = t3.rawManifest;
      op = h.findOp raw;
      roles = t3.resolvedRoles;
      codex = op [
        "providerInstances"
        "codex"
      ];
      claude = op [
        "providerInstances"
        "claudeAgent"
      ];
      antigravity = op [
        "providerInstances"
        "antigravity"
      ];
      mcp =
        name:
        (op [
          "mcpServers"
          name
        ]).value;
      nordHash = "sha256:${builtins.hashFile "sha256" nordFrost}";
      auroraHash = "sha256:${builtins.hashString "sha256" (builtins.toJSON auroraTheme + "\n")}";
      defaultThemeOp = op [ "defaultTheme" ];
      expectedNordDep = "sha256:${
        builtins.hashString "sha256" (
          builtins.toJSON {
            background = null;
            id = "nord-frost";
            json = nordHash;
          }
        )
      }";
      helperNames = map (p: p.name or "") cfg.home.packages;
      envEntry = name: value: {
        inherit name value;
        sensitive = false;
      };
    in
    lib.mapAttrs' (n: v: lib.nameValuePair "full-${label}: ${n}" v) {
      "no failing assertions" = h.failingMessages cfg == [ ];

      "codex is a recordEntry with escaped launchArgs and package binaryPath" =
        codex.strategy == "recordEntry"
        && codex.retire == "removeEntryIfOwned"
        && codex.mode == "enforce"
        && codex.value.driver == "codex"
        && codex.value.enabled
        && codex.value.config.launchArgs == "--flag 'two words'"
        && lib.hasPrefix builtins.storeDir codex.value.config.binaryPath
        && lib.hasSuffix "/bin/codex" codex.value.config.binaryPath;
      "claudeAgent leaves ownership defaults to retire none" =
        claude.strategy == "leaves"
        && claude.retire == "none"
        && claude.mode == "default"
        &&
          claude.value.config == {
            binaryPath = "/usr/bin/claude";
            homePath = "~/.claude";
            customModels = [ "custom-a" ];
          };
      "antigravity is declared disabled" =
        antigravity.value == {
          driver = "antigravity";
          enabled = false;
        };
      "providerModelPreferences is one recordEntry per instance" =
        !(h.hasOp raw [ "providerModelPreferences" ])
        &&
          (op [
            "providerModelPreferences"
            "codex"
          ]) == {
            id = "server.providerModelPreferences.codex";
            target = "serverSettings";
            path = [
              "providerModelPreferences"
              "codex"
            ];
            mode = "default";
            strategy = "recordEntry";
            value = {
              hiddenModels = [ "gpt-old" ];
              modelOrder = [ "gpt-6-luna" ];
            };
            retire = "removeEntryIfOwned";
            source = "programs.t3.providers.codex.{hiddenModels,modelOrder}";
          }
        &&
          (op [
            "providerModelPreferences"
            "claudeAgent"
          ]).value == {
            hiddenModels = [ ];
            modelOrder = [ "custom-a" ];
          };

      "roles.default skips disabled antigravity and resolves opus" =
        roles.default == {
          modelName = "opus";
          t3 = models.opus.t3;
          t3Options = [
            {
              id = "effort";
              value = "high";
            }
            {
              id = "thinking";
              value = true;
            }
          ];
          claude = models.opus.claude // {
            extra = { };
          };
          codex = models.opus.codex // {
            extra = { };
          };
          agy = models.opus.agy // {
            effort = null;
            extra = { };
          };
          mode = "default";
        };
      "roles.default compiles to defaultModelSelection" =
        (op [ "defaultModelSelection" ]) == {
          id = "server.defaultModelSelection";
          target = "serverSettings";
          path = [ "defaultModelSelection" ];
          mode = "default";
          strategy = "atomic";
          retire = "removeKey";
          source = "programs.t3.roles.default";
          value = {
            instanceId = "claudeAgent";
            model = "claude-opus-4-6";
            options = [
              {
                id = "effort";
                value = "high";
              }
              {
                id = "thinking";
                value = true;
              }
            ];
          };
        };
      "roles.textGeneration resolves astra on codex in enforce mode" =
        roles.textGeneration.modelName == "astra"
        && roles.textGeneration.t3.instanceId == "codex"
        && roles.textGeneration.mode == "enforce"
        && (op [ "textGenerationModelSelection" ]).mode == "enforce"
        && (op [ "textGenerationModelSelection" ]).retire == "removeKey";
      "roles.fallback is a raw ModelSelection" =
        roles.fallback.modelName == null
        && roles.fallback.claude == null
        &&
          roles.fallback.t3 == {
            instanceId = "codex";
            model = "gpt-6-luna";
            options.reasoningEffort = "low";
          }
        &&
          (op [ "fallbackModelSelection" ]).value == {
            instanceId = "codex";
            model = "gpt-6-luna";
            options = [
              {
                id = "reasoningEffort";
                value = "low";
              }
            ];
          };
      "unset role slots stay null" =
        roles.reviewGuide == null
        && roles.sourceControlWriter == null
        && roles.speechPostProcessing == null;

      "mcp canonical stdio is normalized" =
        mcp "canonical-stdio" == {
          enabled = true;
          transport = {
            type = "stdio";
            command = "npx";
            args = [
              "-y"
              "@modelcontextprotocol/server-github"
            ];
            env = [ (envEntry "LOG_LEVEL" "debug") ];
          };
        };
      "mcp shorthand stdio is normalized" =
        mcp "short-stdio" == {
          enabled = true;
          transport = {
            type = "stdio";
            command = "uvx";
            args = [ "mcp-server-git" ];
            env = [ (envEntry "GIT_DIR" "/srv/repo") ];
          };
        };
      "mcp canonical http is normalized" =
        mcp "canonical-http" == {
          enabled = true;
          transport = {
            type = "http";
            url = "https://mcp.example.com/canonical";
            headers = [ ];
          };
        };
      "mcp shorthand http is normalized" =
        mcp "short-http" == {
          enabled = true;
          transport = {
            type = "http";
            url = "https://mcp.example.com/short";
            headers = [ (envEntry "X-Trace" "1") ];
          };
        };
      "mcp transport-level shorthand infers stdio" =
        mcp "transport-short" == {
          enabled = true;
          transport = {
            type = "stdio";
            command = "npx";
            args = [ ];
            env = [ ];
          };
        };
      "mcp entries are enforced recordEntry ops" = lib.all (
        n:
        let
          o = op [
            "mcpServers"
            n
          ];
        in
        o.strategy == "recordEntry" && o.mode == "enforce" && o.retire == "removeEntryIfOwned"
      ) (builtins.attrNames t3.mcpServers);

      "path theme hashes the fixture" =
        raw.themes.nord-frost.contentHash == nordHash
        && raw.themes.nord-frost.sourcePath == "${nordFrost}"
        && raw.themes.nord-frost.mode == "enforce"
        && raw.themes.nord-frost.retire == "removeFile";
      "attrset theme hashes its rendered JSON" =
        raw.themes.aurora.contentHash == auroraHash
        && lib.hasPrefix builtins.storeDir raw.themes.aurora.sourcePath;
      "defaultTheme emits stampPath, coupledGroup, dependencyHash, and absorbLegacyUnitPaths" =
        defaultThemeOp.value == "nord-frost"
        && defaultThemeOp.stampPath == [ "defaultThemeSetAt" ]
        && defaultThemeOp.coupledGroup == "appearance-theme"
        && defaultThemeOp.dependencyHash == expectedNordDep
        && defaultThemeOp.absorbLegacyUnitPaths == [ [ "defaultThemeSetAt" ] ]
        && !(h.hasOp raw [ "defaultThemeSetAt" ]);

      "desktop and client settings target their files with v2 deferral metadata" =
        raw.schemaVersion == 2
        &&
          raw.capabilities.serverClientSettingsSync == (if upstreamSync then "supported" else "unsupported")
        && raw.targets.desktopSettings.consumer == "desktop"
        && raw.targets.desktopSettings.deferLocks == [ t3.desktop.lockPath ]
        && raw.targets.clientSettings.consumer == "desktop"
        && raw.targets.clientSettings.deferLocks == [ t3.desktop.lockPath ]
        && raw.targets.clientSettings.persistence == "dense"
        && raw.targets.clientSettings.legacyWrapperKey == "settings"
        &&
          raw.targets.themes.themeBackgroundPrecedence == [
            "webp"
            "png"
            "jpg"
            "jpeg"
          ]
        && (op [ "updateChannel" ]).target == "desktopSettings"
        && (op [ "updateChannel" ]).id == "desktop.updateChannel"
        && (op [ "updateChannel" ]).value == "latest"
        && (op [ "timestampFormat" ]).target == "clientSettings"
        && (op [ "timestampFormat" ]).value == "24-hour";
      "keybindings keep the optional when clause" =
        (op [ ]).strategy == "keybindingRules"
        && (op [ ]).mode == "default"
        &&
          (op [ ]).value == [
            {
              key = "mod+k";
              command = "commandPalette.toggle";
            }
            {
              key = "mod+shift+k";
              command = "commandPalette.toggle";
              when = "!terminalFocus";
            }
          ];
      "migrations are emitted in order with automatic dense-default migration" =
        raw.migrations == [
          {
            id = "import-legacy-nix-defaults";
            version = 1;
            target = "serverSettings";
            kind = "importLegacySeedLedger";
            params = {
              legacyRelativePath = ".nix-defaults-seeded.json";
              deleteAfterImport = false;
            };
          }
          {
            id = "drop-dead-setting";
            version = 2;
            target = "serverSettings";
            kind = "removeKey";
            params.path = [ "codexAccountUsageEnabled" ];
          }
          {
            id = "reconcile-dense-defaults";
            version = 1;
            target = "clientSettings";
            kind = "reconcileDenseDefaults";
            params.target = "clientSettings";
          }
        ];
      "leaves, setMembers and seedOnce settings" =
        (op [ "storageCleanup" ]).strategy == "leaves"
        && (op [ "storageCleanup" ]).retire == "removeKey"
        && (op [ "disabledSkills" ]).strategy == "setMembers"
        && (op [ "disabledSkills" ]).retire == "removeOwnedMembers"
        && (op [ "sidebarAutoSettleAfterDays" ]).mode == "seedOnce"
        && (op [ "sidebarAutoSettleAfterDays" ]).retire == "none";

      "T3CODE_HOME session variable equals baseDir" =
        cfg.home.sessionVariables.T3CODE_HOME == t3.baseDir
        && t3.baseDir == "${cfg.home.homeDirectory}/.t3";
      "activation reconciles the profile" = cfg.home.activation ? iced-t3-reconcile;
      "iced-t3 and its diff and adopt aliases are installed" =
        builtins.elem "iced-t3" helperNames
        && builtins.elem "iced-t3-diff" helperNames
        && builtins.elem "iced-t3-adopt" helperNames;
      "serverSpec command wraps t3 serve" =
        let
          cmd = t3.serverSpec.command;
        in
        lib.hasSuffix "/bin/t3-reconcile" (builtins.head cmd)
        && builtins.elemAt cmd 1 == "exec"
        && lib.all (a: builtins.elem a cmd) [
          "--state-dir"
          "--manifest"
          "--"
          "serve"
          "--base-dir"
          "--host"
          "--port"
          "4888"
          "--tailscale-serve"
          "--tailscale-serve-port"
          "8443"
        ];
      "no fork features are required" = t3.effectiveRequiredFeatures == upstreamFeatures;
    };

  linuxService = fullLinux.systemd.user.services.t3.Service;
  darwinAgent = fullDarwin.launchd.agents.t3.config;
  linuxBaseDir = fullLinux.programs.t3.baseDir;
  darwinBaseDir = fullDarwin.programs.t3.baseDir;

  serviceChecks = {
    "linux: systemd user service" =
      builtins.length (lib.toList linuxService.ExecStart) == 1
      && lib.hasPrefix builtins.storeDir (builtins.head (lib.toList linuxService.ExecStart))
      && lib.hasSuffix "/bin/iced-t3-server" (builtins.head (lib.toList linuxService.ExecStart))
      && linuxService.UMask == "0077"
      && linuxService.Restart == "on-failure"
      && linuxService.StandardOutput == "null"
      && linuxService.StandardError == "journal"
      && linuxService.EnvironmentFile == "/run/secrets/t3.env"
      && builtins.elem "T3CODE_HOME=${linuxBaseDir}" linuxService.Environment
      && builtins.elem "T3_LOG_LEVEL=info" linuxService.Environment
      && !(builtins.any (lib.hasPrefix "OPENSSL_CONF=") linuxService.Environment)
      && fullLinux.systemd.user.services.t3.Install.WantedBy == [ "default.target" ];
    "linux: no launchd agent" = !(fullLinux.launchd.agents ? t3);
    "darwin: launchd agent" =
      fullDarwin.launchd.agents.t3.enable
      && darwinAgent.ProgramArguments == fullDarwin.programs.t3.serverSpec.command
      && builtins.elemAt darwinAgent.ProgramArguments 1 == "exec"
      && builtins.elem "serve" darwinAgent.ProgramArguments
      && darwinAgent.Umask == 63
      && darwinAgent.KeepAlive == true
      && darwinAgent.RunAtLoad == true
      && darwinAgent.StandardOutPath == "/dev/null"
      && darwinAgent.StandardErrorPath == "${darwinBaseDir}/launchd.err.log"
      && darwinAgent.EnvironmentVariables.T3CODE_HOME == darwinBaseDir
      && darwinAgent.EnvironmentVariables.HOME == "/Users/alice"
      && darwinAgent.EnvironmentVariables.T3_LOG_LEVEL == "info"
      && !(darwinAgent.EnvironmentVariables ? OPENSSL_CONF)
      && !(darwinAgent ? EnvironmentFile);
    "darwin: no systemd user service" = !(fullDarwin.systemd.user.services ? t3);
  }
  //
    lib.concatMapAttrs
      (
        label: cfg:
        let
          t3 = cfg.programs.t3;
          spec = t3.serverSpec;
        in
        {
          "packageOnly-${label}: no service and no activation" =
            !(cfg.systemd.user.services ? t3)
            && !(cfg.launchd.agents ? t3)
            && !(cfg.home.activation ? iced-t3-reconcile)
            && h.failingMessages cfg == [ ];
          "packageOnly-${label}: wrapper and serverSpec are exported" =
            t3.wrapperPackage != null
            && spec.packageOnly
            && spec.port == 4888
            && spec.compiledManifest != null
            && spec.wrapperPackage != null
            && spec.environment.T3CODE_HOME == t3.baseDir
            && builtins.elem "serve" spec.command
            && spec.reconcilerPackage != null
            && spec.runtimePackage != null
            && spec.baseDir == t3.baseDir
            && spec.stateDir == t3.stateDir;
        }
      )
      {
        linux = packageOnlyLinux;
        darwin = packageOnlyDarwin;
      };

  themeChecks = {
    "themes: changing theme content changes defaultTheme dependencyHash" =
      themeDepHash themeVariant != themeDepHash fullNative
      && lib.hasPrefix "sha256:" (themeDepHash themeVariant)
      &&
        themeVariant.programs.t3.rawManifest.themes.nord-frost.contentHash
        != fullNative.programs.t3.rawManifest.themes.nord-frost.contentHash;
  };

  preferences = t3With {
    providerModelPreferencesMode = "seedOnce";
    providers = {
      work = {
        driver = "claudeAgent";
        hiddenModels = [
          "claude-old"
          "claude-old"
        ];
      };
      "my.codex" = {
        driver = "codex";
        modelOrder = [ "gpt-6-luna" ];
      };
      plain.driver = "codex";
    };
  };
  preferenceOps = lib.filter (
    o: builtins.head o.path == "providerModelPreferences"
  ) preferences.programs.t3.rawManifest.operations;

  preferenceChecks = {
    "preferences: no failing assertions" = h.failingMessages preferences == [ ];
    "preferences: only instances with preferences get an entry" =
      map (o: o.path) preferenceOps == [
        [
          "providerModelPreferences"
          "my.codex"
        ]
        [
          "providerModelPreferences"
          "work"
        ]
      ];
    "preferences: entries follow providerModelPreferencesMode" = lib.all (
      o: o.strategy == "recordEntry" && o.mode == "seedOnce" && o.retire == "none"
    ) preferenceOps;
    "preferences: hiddenModels are deduplicated" =
      (h.findOp preferences.programs.t3.rawManifest [
        "providerModelPreferences"
        "work"
      ]).value == {
        hiddenModels = [ "claude-old" ];
        modelOrder = [ ];
      };
    "preferences: dotted instance ids keep one path segment and a quoted source" =
      (h.findOp preferences.programs.t3.rawManifest [
        "providerModelPreferences"
        "my.codex"
      ]).source == ''programs.t3.providers."my.codex".{hiddenModels,modelOrder}'';
  };

  hiddenOptions = t3With {
    providerModelPreferencesMode = "enforce";
    providers = {
      work = {
        driver = "codex";
        hiddenOptionValues = {
          zeta.reasoningEffort = [
            "minimal"
            "low"
            "minimal"
          ];
          alpha = {
            verbosity = [ "high" ];
            effort = [ "max" ];
            unused = [ ];
          };
          spare = { };
          hollow.effort = [ ];
        };
      };
      "my.claude" = {
        driver = "claudeAgent";
        hiddenModels = [ "claude-old" ];
        modelOrder = [ "claude-opus-5-6" ];
        hiddenOptionValues.claude-opus-5-6.effort = [ "low" ];
      };
      pruned = {
        driver = "codex";
        hiddenModels = [ "gpt-old" ];
        hiddenOptionValues = {
          spare = { };
          hollow.effort = [ ];
        };
      };
      empty = {
        driver = "codex";
        hiddenOptionValues.hollow.effort = [ ];
      };
    };
  };
  hiddenOptionsOp =
    id:
    h.findOp hiddenOptions.programs.t3.rawManifest [
      "providerModelPreferences"
      id
    ];
  preferenceManifest =
    provider:
    builtins.toJSON
      (t3With {
        providers.work = {
          driver = "codex";
        }
        // provider;
      }).programs.t3.rawManifest;

  hiddenOptionChecks = {
    "hidden options: no failing assertions" = h.failingMessages hiddenOptions == [ ];
    "hidden options: values are deduplicated, pruned and serialized in canonical key order" =
      builtins.toJSON (hiddenOptionsOp "work").value
      == ''{"hiddenModels":[],"hiddenOptionValues":{"alpha":{"effort":["max"],"verbosity":["high"]},"zeta":{"reasoningEffort":["minimal","low"]}},"modelOrder":[]}'';
    "hidden options: combine with hiddenModels and modelOrder in one recordEntry" =
      hiddenOptionsOp "my.claude" == {
        id = "server.providerModelPreferences.my.claude";
        target = "serverSettings";
        path = [
          "providerModelPreferences"
          "my.claude"
        ];
        mode = "enforce";
        strategy = "recordEntry";
        value = {
          hiddenModels = [ "claude-old" ];
          hiddenOptionValues.claude-opus-5-6.effort = [ "low" ];
          modelOrder = [ "claude-opus-5-6" ];
        };
        retire = "removeEntryIfOwned";
        source = ''programs.t3.providers."my.claude".{hiddenModels,hiddenOptionValues,modelOrder}'';
      };
    "hidden options: entries that prune to nothing leave the operation as it was" =
      builtins.toJSON (hiddenOptionsOp "pruned")
      == ''{"id":"server.providerModelPreferences.pruned","mode":"enforce","path":["providerModelPreferences","pruned"],"retire":"removeEntryIfOwned","source":"programs.t3.providers.pruned.{hiddenModels,modelOrder}","strategy":"recordEntry","target":"serverSettings","value":{"hiddenModels":["gpt-old"],"modelOrder":[]}}'';
    "hidden options: a provider with only empty entries gets no operation" =
      !(h.hasOp hiddenOptions.programs.t3.rawManifest [
        "providerModelPreferences"
        "empty"
      ]);
    "hidden options: empty declarations keep the manifest byte-identical" =
      lib.all
        (
          base:
          lib.all
            (
              hiddenOptionValues:
              preferenceManifest (base // { inherit hiddenOptionValues; }) == preferenceManifest base
            )
            [
              { }
              { spare = { }; }
              { hollow.effort = [ ]; }
            ]
        )
        [
          { }
          { modelOrder = [ "gpt-6-luna" ]; }
        ];
    "hidden options: blank values are rejected by the option type" = h.throws (preferenceManifest {
      hiddenOptionValues.gpt-6-luna.effort = [ " " ];
    });
  };

  sensitive = t3With {
    providers.claudeWork = {
      driver = "claudeAgent";
      fork.sensitive = true;
    };
  };
  selfText = t3With {
    providers.claudeLocal = {
      driver = "claudeAgent";
      fork.selfTextGeneration = true;
    };
  };
  environmentTags = t3With { settings.default.environmentTags = [ "prod" ]; };

  plainPreference = {
    hiddenModels = [ ];
    modelOrder = [ "gpt-6-luna" ];
  };
  hiddenPreference = plainPreference // {
    hiddenOptionValues.gpt-6-luna.reasoningEffort = [ "minimal" ];
  };
  clearedPreference = plainPreference // {
    hiddenOptionValues = { };
  };
  preferenceOperation = path: strategy: value: {
    id = "freeze.providerModelPreferences";
    target = "serverSettings";
    mode = "default";
    retire = "none";
    inherit path strategy value;
  };
  hiddenOptionSources = {
    "a typed provider".providers.work = {
      driver = "codex";
      hiddenOptionValues.gpt-6-luna.reasoningEffort = [ "minimal" ];
    };
    "settings.default".settings.default.providerModelPreferences.work = hiddenPreference;
    "settings.enforce with an empty object".settings.enforce.providerModelPreferences = {
      other = plainPreference;
      work = clearedPreference;
    };
    "settings.seedOnce with a dotted key".settings.seedOnce."providerModelPreferences.work" =
      hiddenPreference;
    "settings.leaves".settings.leaves.providerModelPreferences.value.work = hiddenPreference;
    "extraOperations".extraOperations = [
      (preferenceOperation [
        "providerModelPreferences"
        "work"
      ] "recordEntry" hiddenPreference)
    ];
    "extraOperations with an empty object".extraOperations = [
      (preferenceOperation [
        "providerModelPreferences"
        "work"
      ] "recordEntry" clearedPreference)
    ];
  };
  plainPreferenceSources = {
    "an empty typed provider".providers.work = {
      driver = "codex";
      hiddenModels = [ "gpt-old" ];
      hiddenOptionValues.gpt-6-luna.reasoningEffort = [ ];
    };
    "plain settings".settings.default.providerModelPreferences.work = plainPreference;
    "null settings".settings.default.providerModelPreferences = null;
    "plain extraOperations".extraOperations = [
      (preferenceOperation [
        "providerModelPreferences"
        "work"
      ] "recordEntry" plainPreference)
    ];
  };
  featuresOf = settings: (t3With settings).programs.t3.effectiveRequiredFeatures;

  forkChecks = {
    "fork: sensitive provider requires sensitiveProviderInstances" =
      builtins.elem "sensitiveProviderInstances" sensitive.programs.t3.effectiveRequiredFeatures
      && sensitive.programs.t3.sensitiveInstances == [ "claudeWork" ]
      && sensitive.programs.t3.serverSpec.environment.T3CODE_SENSITIVE_PROVIDER_INSTANCES == "claudeWork";
    "fork: self text generation requires selfTextGeneration" =
      builtins.elem "selfTextGeneration" selfText.programs.t3.effectiveRequiredFeatures
      && selfText.programs.t3.selfTextGenerationInstances == [ "claudeLocal" ]
      &&
        selfText.programs.t3.serverSpec.environment.T3CODE_SELF_TEXT_GENERATION_PROVIDER_INSTANCES
        == "claudeLocal";
    "fork: a disabled sensitive provider adds no feature" =
      let
        cfg = t3With {
          providers.claudeWork = {
            driver = "claudeAgent";
            enabled = false;
            fork.sensitive = true;
          };
        };
      in
      cfg.programs.t3.effectiveRequiredFeatures == upstreamFeatures
      && !(cfg.programs.t3.serverSpec.environment ? T3CODE_SENSITIVE_PROVIDER_INSTANCES);
    "fork: environmentTags is emitted with its option source" =
      (h.findOp environmentTags.programs.t3.rawManifest [ "environmentTags" ]).source
      == "programs.t3.settings.default.environmentTags";
  }
  // lib.mapAttrs' (
    name: settings:
    lib.nameValuePair "fork: hiddenOptionValues from ${name} requires hiddenOptionValues" (
      featuresOf settings == upstreamFeatures ++ [ "hiddenOptionValues" ]
    )
  ) hiddenOptionSources
  // lib.mapAttrs' (
    name: settings:
    lib.nameValuePair "fork: ${name} adds no hiddenOptionValues feature" (
      featuresOf settings == upstreamFeatures
    )
  ) plainPreferenceSources;

  deadKey = t3With { settings.enforce.codexAccountUsageEnabled = true; };
  badDriver = t3With {
    providers.bad = {
      driver = "codex";
      extraConfig.binaryPath = 12345;
    };
  };

  rawOf = settings: (t3With settings).programs.t3.rawManifest;
  specOf = settings: (t3With settings).programs.t3.serverSpec;
  policyOf =
    settings:
    (t3With {
      policy = {
        enable = true;
        inherit settings;
      };
    }).programs.t3.policyFile;
  policySupportOf =
    supportUrl:
    (t3With {
      policy = {
        enable = true;
        inherit supportUrl;
      };
    }).programs.t3.policyFile;

  secretCases = {
    "mcp Authorization header" = {
      rejected = rawOf {
        mcpServers.api.url = "https://mcp.example.com";
        mcpServers.api.headers.Authorization = "Bearer secret";
      };
      control = rawOf {
        mcpServers.api.url = "https://mcp.example.com";
        mcpServers.api.headers.Authorization = "";
      };
    };
    "mcp X-API-Key header" = {
      rejected = rawOf {
        mcpServers.api.url = "https://mcp.example.com";
        mcpServers.api.headers."X-API-Key" = "sk-secret";
      };
      control = rawOf {
        mcpServers.api.url = "https://mcp.example.com";
        mcpServers.api.headers."X-Trace" = "sk-secret";
      };
    };
    "mcp GITHUB_TOKEN env" = {
      rejected = rawOf {
        mcpServers.gh.command = "npx";
        mcpServers.gh.env.GITHUB_TOKEN = "ghp_secret";
      };
      control = rawOf {
        mcpServers.gh.command = "npx";
        mcpServers.gh.env.GITHUB_TOKEN = "";
      };
    };
    "mcp sensitive env entry" = {
      rejected = rawOf {
        mcpServers.gh.command = "npx";
        mcpServers.gh.env = [
          {
            name = "FOO";
            value = "secret";
            sensitive = true;
          }
        ];
      };
      control = rawOf {
        mcpServers.gh.command = "npx";
        mcpServers.gh.env = [
          {
            name = "FOO";
            value = "";
            sensitive = true;
          }
        ];
      };
    };
    "policy cloudSpeechCredentials" = {
      rejected = policyOf { "cloudSpeechCredentials.openai" = "sk-secret"; };
      control = policyOf {
        "cloudSpeechCredentials.openai" = {
          provider = "1password";
          reference = "op://vault/openai/key";
        };
      };
    };
    "server T3CODE_AUTH_TOKEN" = {
      rejected = specOf { server.environment.T3CODE_AUTH_TOKEN = "tok"; };
      control = specOf { server.environment.T3CODE_AUTH_MODE = "tok"; };
    };
    "server OPENAI_API_KEY" = {
      rejected = specOf { server.environment.OPENAI_API_KEY = "sk-secret"; };
      control = specOf { server.environment.OPENAI_API_KEY = ""; };
    };
    "server environmentFile in the store" = {
      rejected = specOf { server.environmentFile = "${pkgs.writeText "s" "x"}"; };
      control = specOf { server.environmentFile = "/run/secrets/t3.env"; };
    };
    "mcp non-HTTP URL credentials in env" = {
      rejected = rawOf {
        mcpServers.db.command = "npx";
        mcpServers.db.env.DATABASE_URL = "postgres://admin:secret@db.internal:5432/prod";
      };
      control = rawOf {
        mcpServers.db.command = "npx";
        mcpServers.db.env.DATABASE_URL = "postgres://db.internal:5432/prod";
      };
    };
    "mcp embedded HTTP URL credentials in args" = {
      rejected = rawOf {
        mcpServers.api.command = "npx";
        mcpServers.api.args = [ "--url=https://user:secret@api.internal" ];
      };
      control = rawOf {
        mcpServers.api.command = "npx";
        mcpServers.api.args = [ "--url=https://api.internal" ];
      };
    };
    "migration URL credentials in onlyIfValueEquals" = {
      rejected = rawOf {
        migrations = [
          {
            id = "drop-old-db";
            version = 1;
            target = "serverSettings";
            kind = "removeKey";
            params = {
              path = [ "environmentName" ];
              onlyIfValueEquals = "postgres://admin:secret@db.internal:5432/prod";
            };
          }
        ];
      };
      control = rawOf {
        migrations = [
          {
            id = "drop-old-db";
            version = 1;
            target = "serverSettings";
            kind = "removeKey";
            params = {
              path = [ "environmentName" ];
              onlyIfValueEquals = "postgres://db.internal:5432/prod";
            };
          }
        ];
      };
    };
    "nested projectSettingsOverrides mcpServers secret" = {
      rejected = rawOf {
        settings.default."projectSettingsOverrides.myproj.mcpServers.gh" = {
          enabled = true;
          transport = {
            type = "stdio";
            command = "npx";
            args = [ ];
            env = [
              {
                name = "GITHUB_TOKEN";
                value = "ghp_nested_secret";
                sensitive = false;
              }
            ];
          };
        };
      };
      control = rawOf {
        settings.default."projectSettingsOverrides.myproj.mcpServers.gh" = {
          enabled = true;
          transport = {
            type = "stdio";
            command = "npx";
            args = [ ];
            env = [
              {
                name = "GITHUB_TOKEN";
                value = "";
                sensitive = false;
              }
            ];
          };
        };
      };
    };
    "mcp args --api-key flag" = {
      rejected = rawOf {
        mcpServers.api = {
          command = "npx";
          args = [
            "--api-key"
            "sk-secret-arg"
          ];
        };
      };
      control = rawOf {
        mcpServers.api = {
          command = "npx";
          args = [
            "--model"
            "gpt-6-luna"
          ];
        };
      };
    };
    "mcp percent-encoded query token" = {
      rejected = rawOf {
        mcpServers.api.url = "https://mcp.example.com/sse?%74oken=secret123";
      };
      control = rawOf {
        mcpServers.api.url = "https://mcp.example.com/sse?version=1";
      };
    };
    "server extraArgs secret flag" = {
      rejected = specOf {
        server.extraArgs = [
          "--auth-token"
          "tok_secret_arg"
        ];
      };
      control = specOf {
        server.extraArgs = [ "--verbose" ];
      };
    };
    "policy supportUrl credentials" = {
      rejected = policySupportOf "https://user:secret@example.com/support";
      control = policySupportOf "https://example.com/support";
    };
    "policy supportUrl percent-encoded token" = {
      rejected = policySupportOf "https://example.com/support?%74oken=secret123";
      control = policySupportOf "https://example.com/support?lang=en";
    };
    "provider hiddenOptionValues URL credentials" = {
      rejected = rawOf {
        providers.work.driver = "codex";
        providers.work.hiddenOptionValues.gpt-6-luna.endpoint = [ "https://user:secret@api.internal" ];
      };
      control = rawOf {
        providers.work.driver = "codex";
        providers.work.hiddenOptionValues.gpt-6-luna.endpoint = [ "https://api.internal" ];
      };
    };
    "theme css embedded credentials" = {
      rejected = rawOf {
        themes.bad = {
          settings = auroraTheme;
          css = ".x { background: url(https://user:secret@example.com/bg.png); }";
        };
      };
      control = rawOf {
        themes.good = {
          settings = auroraTheme;
          css = "[data-slot=\"sidebar\"] { opacity: 0.9; }";
        };
      };
    };
  };
  secretChecks = lib.concatMapAttrs (name: c: {
    "secret rejected at eval: ${name}" = h.throws c.rejected;
    "secret control evaluates: ${name}" = h.evaluates c.control;
  }) secretCases;

  badHiddenOptionKeys =
    let
      badKeys = {
        "an empty" = "";
        "a blank" = "   ";
        "an outPath" = "outPath";
      };
      refuses =
        hiddenOptionValues: message:
        let
          cfg = t3With {
            providers.work = {
              driver = "codex";
              hiddenModels = [ "gpt-old" ];
              inherit hiddenOptionValues;
            };
          };
        in
        h.assertionFails cfg [
          "programs.t3.providers.work.hiddenOptionValues"
          message
        ]
        && !(lib.hasInfix "providerModelPreferences" (builtins.toJSON cfg.programs.t3.rawManifest));
    in
    lib.concatMapAttrs (name: key: {
      "assertion: hiddenOptionValues with ${name} model name" =
        refuses { ${key}.effort = [ "low" ]; } "model names must not be blank"
        && refuses { ${key} = { }; } "model names must not be blank";
      "assertion: hiddenOptionValues with ${name} option id" =
        refuses { gpt-6-luna.${key} = [ "low" ]; } "option ids must not be blank"
        && refuses { gpt-6-luna.${key} = [ ]; } "option ids must not be blank";
    }) badKeys;

  stub = pkgs.writeShellScriptBin "t3-reconcile" "exit 0";
  assertionChecks = badHiddenOptionKeys // {
    "assertion: role without a usable candidate" =
      h.assertionFails
        (t3With {
          providers.antigravity = {
            driver = "antigravity";
            enabled = false;
          };
          models.neon.t3 = {
            instanceId = "antigravity";
            model = "gemini-neon";
          };
          models.nova.t3 = {
            instanceId = "ghost";
            model = "ghost-nova";
          };
          roles.default = [
            "neon"
            "nova"
          ];
        })
        [
          "programs.t3.roles.default"
          "no candidate model"
          "neon (instanceId 'antigravity': provider instance is disabled)"
          "nova (instanceId 'ghost': instance is not declared in programs.t3.providers"
        ];
    "assertion: keybindings enforce and default" = h.assertionFails (t3With {
      keybindings.enforce = [
        {
          key = "mod+k";
          command = "commandPalette.toggle";
        }
      ];
      keybindings.default = [
        {
          key = "mod+j";
          command = "commandPalette.toggle";
        }
      ];
    }) [ "programs.t3.keybindings: set either enforce or default, not both" ];
    "assertion: server without reconcilerPackage" = h.assertionFails (t3With {
      reconcilerPackage = null;
      server.enable = true;
    }) [ "programs.t3.reconcilerPackage must be set" ];
    "assertion: server with a mismatched stateDir" = h.assertionFails (t3With {
      reconcilerPackage = stub;
      server.enable = true;
      stateDir = "/srv/t3-elsewhere";
    }) [ "programs.t3.stateDir must be ${h.homeDirectory pkgs}/.t3/userdata" ];
  };

  minimalChecks = {
    "minimal: no failing assertions without reconcilerPackage" = h.failingMessages minimal == [ ];
    "minimal: compiles without wrapper, policy or helpers" =
      minimalT3.compiledManifest != null
      && minimalT3.wrapperPackage == null
      && minimalT3.policyFile == null
      && !(minimal.home.activation ? iced-t3-reconcile)
      && !(lib.any (
        p: (p.name or "") == "iced-t3" || lib.hasPrefix "iced-t3-" (p.name or "")
      ) minimal.home.packages);
    "minimal: providerModelPreferences is not emitted" =
      !(h.hasOp minimalT3.rawManifest [ "providerModelPreferences" ]);
    "disabled: evaluates to empty outputs" =
      disabledT3.compiledManifest == null
      && disabledT3.wrapperPackage == null
      && disabledT3.policyFile == null
      && disabledT3.resolvedRoles == { }
      && disabledT3.rawManifest == { }
      && disabledT3.serverSpec == { }
      && !(disabled.home.sessionVariables ? T3CODE_HOME)
      && !(disabled.home.activation ? iced-t3-reconcile)
      && h.failingMessages disabled == [ ];
  };

  hostOptionChecks =
    let
      managedServices.programs.t3 = {
        enable = true;
        desktop.enable = true;
        server.enable = true;
      };
      linuxWithoutLaunchd = h.mkMinimalHome linuxPkgs [
        { disabledModules = [ "launchd/default.nix" ]; }
        managedServices
      ];

      homeStub =
        { lib, ... }:
        {
          options = {
            assertions = lib.mkOption {
              type = lib.types.listOf lib.types.unspecified;
              default = [ ];
            };
            home = lib.mkOption { type = lib.types.attrsOf lib.types.anything; };
          };
        };
      launchdStub =
        { lib, ... }:
        {
          options.launchd.agents = lib.mkOption {
            type = lib.types.attrsOf lib.types.anything;
            default = { };
          };
        };
      mkStubHome =
        evalPkgs: modules:
        ((h.homeLib evalPkgs).evalModules {
          modules = [
            self.homeManagerModules.default
            homeStub
            {
              _module.args.pkgs = evalPkgs;
              home.homeDirectory = h.homeDirectory evalPkgs;
            }
          ]
          ++ modules;
        }).config;
      darwinWithoutSystemd = mkStubHome darwinPkgs [
        launchdStub
        managedServices
      ];
      unsupportedSystem = mkStubHome nixpkgs.legacyPackages.riscv64-linux [ ];
    in
    {
      "host options: linux evaluates without the launchd module" =
        h.evaluates linuxWithoutLaunchd.programs.t3.enable
        && !(linuxWithoutLaunchd ? launchd)
        && h.failingMessages linuxWithoutLaunchd == [ ]
        && linuxWithoutLaunchd.systemd.user.services ? t3
        && linuxWithoutLaunchd.systemd.user.services ? iced-t3-desktop
        && linuxWithoutLaunchd.systemd.user.paths ? iced-t3-desktop;
      "host options: darwin evaluates without the systemd module" =
        h.evaluates darwinWithoutSystemd.programs.t3.enable
        && !(darwinWithoutSystemd ? systemd)
        && h.failingMessages darwinWithoutSystemd == [ ]
        && darwinWithoutSystemd.launchd.agents ? t3
        && darwinWithoutSystemd.launchd.agents ? iced-t3-desktop;
      "host options: reconcilerPackage defaults to null on unsupported systems" =
        unsupportedSystem.programs.t3.reconcilerPackage == null;
    };

  moduleMergeChecks =
    let
      roleWrappers = enabled [
        {
          programs.t3 = {
            providers.codex.driver = "codex";
            providers.claudeAgent.driver = "claudeAgent";
            inherit models;
            roles = {
              default.selection = lib.mkDefault [ "opus" ];
              fallback.selection = lib.mkDefault "astra";
              textGeneration.selection = lib.mkIf true [ "astra" ];
            };
          };
        }
      ];
      themePathOverride = enabled [
        { programs.t3.themes.nord-frost = nordFrost; }
        { programs.t3.themes.nord-frost.mode = "default"; }
      ];
      themeAttrsOverride = enabled [
        { programs.t3.themes.aurora = auroraTheme; }
        { programs.t3.themes.aurora.mode = "default"; }
      ];
    in
    {
      "merge: role selection supports mkDefault and mkIf wrappers" =
        h.failingMessages roleWrappers == [ ]
        && roleWrappers.programs.t3.resolvedRoles.default.modelName == "opus"
        && roleWrappers.programs.t3.resolvedRoles.fallback.modelName == "astra"
        && roleWrappers.programs.t3.resolvedRoles.textGeneration.modelName == "astra";
      "merge: path theme allows partial mode override in second module" =
        h.failingMessages themePathOverride == [ ]
        && themePathOverride.programs.t3.rawManifest.themes.nord-frost.mode == "default";
      "merge: attrset theme allows partial mode override without polluting JSON" =
        h.failingMessages themeAttrsOverride == [ ]
        && themeAttrsOverride.programs.t3.rawManifest.themes.aurora.mode == "default"
        && !(themeAttrsOverride.programs.t3.themes.aurora.settings ? mode);
    };

  pngBg = ../fixtures/theme-bg.png;
  webpBg = ../fixtures/theme-bg.webp;
  gifBg = ../fixtures/theme-bg.gif;
  cssFileFixture = ../fixtures/theme-extra.css;

  ownerDbCfg = t3With {
    reconcilerPackage = stub;
    desktop.enable = true;
    clientSettings.default.timestampFormat = "24-hour";
    server = {
      enable = true;
      serverOwnerDb = "/var/lib/t3/owner.db";
    };
  };

  v2Checks =
    let
      serverOnlyClient = t3With {
        reconcilerPackage = stub;
        server.enable = true;
        clientSettings.default.timestampFormat = "24-hour";
      };
      serverOnlyDesktop = t3With {
        reconcilerPackage = stub;
        server.enable = true;
        desktopSettings.default.updateChannel = "latest";
      };
      serverOnlyAllowed = t3With {
        reconcilerPackage = stub;
        server.enable = true;
        allowServerOnlyClientSettings = true;
        clientSettings.default.timestampFormat = "24-hour";
      };
      serverOnlySyncOptIn = t3With {
        reconcilerPackage = stub;
        server.enable = true;
        runtime.requiredFeatures = [ "serverClientSettingsSync" ];
        clientSettings.default.timestampFormat = "24-hour";
      };

      linuxDesktopPercent = h.mkHome linuxPkgs [
        {
          home.sessionVariables.XDG_CONFIG_HOME = "/home/alice/.config 100%";
          programs.t3 = {
            enable = true;
            reconcilerPackage = stub;
            desktop.enable = true;
          };
        }
      ];

      customFrontendOk = t3With {
        reconcilerPackage = stub;
        desktop = {
          enable = true;
          customFrontend.directory = "/opt/t3-frontend";
        };
      };
      customFrontendEnforce = t3With {
        reconcilerPackage = stub;
        desktop.enable = true;
        desktopSettings.enforce.customFrontend = {
          directory = "/opt/t3-frontend";
        };
      };
      customFrontendSeedOnce = t3With {
        reconcilerPackage = stub;
        desktop.enable = true;
        desktopSettings.seedOnce.customFrontend = {
          directory = "/opt/t3-frontend";
        };
      };

      themeAssets = t3With {
        themes = {
          inline-css = {
            settings = auroraTheme;
            css = "[data-slot=\"sidebar\"] { opacity: 0.9; }\n";
          };
          file-css-bg = {
            source = nordFrost;
            cssFile = cssFileFixture;
            background = pngBg;
          };
        };
        defaultTheme = "file-css-bg";
      };
      themeAssetsWebp = t3With {
        themes.file-css-bg = {
          source = nordFrost;
          cssFile = cssFileFixture;
          background = webpBg;
        };
        defaultTheme = "file-css-bg";
      };
      themeBothCss = t3With {
        themes.bad = {
          settings = auroraTheme;
          css = ".a { opacity: 1; }";
          cssFile = cssFileFixture;
        };
      };
      themeConflictCss = t3With {
        themes.bad = {
          settings = auroraTheme // {
            css = ".a { opacity: 1; }";
          };
          css = ".b { opacity: 0.5; }";
        };
      };
      themeBadBg = t3With {
        themes.bad = {
          settings = auroraTheme;
          background = gifBg;
        };
      };

      serverSeeds = t3With {
        themes.nord-frost = nordFrost;
        defaultTheme = "nord-frost";
        defaultAppearance = "dark";
        defaultSidebarRowLayout = {
          top = [
            "projectIcon"
            "projectName"
            "spacer"
            "time"
          ];
          middle = [ "title" ];
          bottom = [ "agents" ];
          hidden = [ ];
        };
      };
      stockSidebarSeed = t3With {
        defaultSidebarRowLayout = { };
      };
      stampOverlap = t3With {
        themes.nord-frost = nordFrost;
        defaultTheme = "nord-frost";
        settings.default.defaultThemeSetAt = "2026-01-01T00:00:00.000Z";
      };

      denseDefaultOff = t3With {
        reconcilerPackage = stub;
        desktop.enable = true;
        clientSettings = {
          migrateDenseDefaults = false;
          default.timestampFormat = "24-hour";
        };
      };
      denseEnforceOnly = t3With {
        reconcilerPackage = stub;
        desktop.enable = true;
        clientSettings.enforce.timestampFormat = "24-hour";
      };

      stockRuntime = self.packages.${pkgs.stdenv.hostPlatform.system}.t3-runtime;
      fakeClientDir = pkgs.runCommand "iced-t3-fake-client" { } ''
        mkdir -p "$out"
        printf '<!doctype html><html></html>\n' > "$out/index.html"
      '';
      customClientRuntime = self.lib.withCustomClient {
        inherit pkgs;
        runtime = stockRuntime;
        clientDir = fakeClientDir;
      };
      customClientHome = t3With {
        runtime.package = customClientRuntime;
      };

      fileCssBgSpec = themeAssets.programs.t3.rawManifest.themes.file-css-bg;
      inlineCssExpected =
        builtins.toJSON (
          auroraTheme
          // {
            css = "[data-slot=\"sidebar\"] { opacity: 0.9; }\n";
          }
        )
        + "\n";
      seedsRaw = serverSeeds.programs.t3.rawManifest;
      appearanceOp = h.findOp seedsRaw [ "defaultAppearance" ];
      themeSeedOp = h.findOp seedsRaw [ "defaultTheme" ];
      sidebarOp = h.findOp seedsRaw [ "defaultSidebarRowLayout" ];
    in
    {
      "v2: no-op guard rejects server-only clientSettings without desktop.enable" =
        h.assertionFails serverOnlyClient [
          "clientSettings and desktopSettings are not consumed by a standalone server"
        ]
        && h.throws serverOnlyClient.programs.t3.rawManifest;
      "v2: no-op guard rejects server-only desktopSettings without desktop.enable" =
        h.assertionFails serverOnlyDesktop [
          "clientSettings and desktopSettings are not consumed by a standalone server"
        ]
        && h.throws serverOnlyDesktop.programs.t3.rawManifest;
      "v2: allowServerOnlyClientSettings overrides standalone server no-op guard" =
        h.failingMessages serverOnlyAllowed == [ ] && h.evaluates serverOnlyAllowed.programs.t3.rawManifest;
      "v2: serverClientSettingsSync requiredFeature allows server-only clientSettings" =
        h.failingMessages serverOnlySyncOptIn == [ ]
        && h.evaluates serverOnlySyncOptIn.programs.t3.rawManifest;

      "v2: linux desktop.enable wires systemd path and oneshot service" =
        fullLinux.systemd.user.paths ? iced-t3-desktop
        &&
          fullLinux.systemd.user.paths.iced-t3-desktop.Path.PathChanged
          == fullLinux.programs.t3.desktop.lockPath
        && fullLinux.systemd.user.paths.iced-t3-desktop.Install.WantedBy == [ "default.target" ]
        && fullLinux.systemd.user.services ? iced-t3-desktop
        && fullLinux.systemd.user.services.iced-t3-desktop.Service.Type == "oneshot"
        && fullLinux.systemd.user.services.iced-t3-desktop.Service.UMask == "0077"
        && !(fullLinux.launchd.agents ? iced-t3-desktop)
        &&
          linuxDesktopPercent.systemd.user.paths.iced-t3-desktop.Path.PathChanged
          == "/home/alice/.config 100%%/t3code-v2/SingletonLock";
      "v2: darwin desktop.enable wires launchd WatchPaths agent" =
        fullDarwin.launchd.agents ? iced-t3-desktop
        && fullDarwin.launchd.agents.iced-t3-desktop.enable
        &&
          fullDarwin.launchd.agents.iced-t3-desktop.config.WatchPaths == [
            fullDarwin.programs.t3.desktop.lockPath
            (dirOf fullDarwin.programs.t3.desktop.lockPath)
          ]
        && fullDarwin.launchd.agents.iced-t3-desktop.config.RunAtLoad == true
        && fullDarwin.launchd.agents.iced-t3-desktop.config.ThrottleInterval == 5
        && fullDarwin.launchd.agents.iced-t3-desktop.config.Umask == 63
        && !(fullDarwin.systemd.user.paths ? iced-t3-desktop);

      "v2: desktop.customFrontend.directory emits default-only desktopSettings op" =
        h.failingMessages customFrontendOk == [ ]
        &&
          (h.findOp customFrontendOk.programs.t3.rawManifest [ "customFrontend" ]) == {
            id = "desktop.customFrontend";
            target = "desktopSettings";
            path = [ "customFrontend" ];
            mode = "default";
            strategy = "atomic";
            value.directory = "/opt/t3-frontend";
            retire = "removeKey";
            source = "programs.t3.desktop.customFrontend.directory";
          };
      "v2: desktopSettings.enforce.customFrontend is rejected" =
        h.assertionFails customFrontendEnforce [
          "programs.t3.desktopSettings.customFrontend must use default mode"
        ]
        && h.throws customFrontendEnforce.programs.t3.rawManifest;
      "v2: desktopSettings.seedOnce.customFrontend is rejected" =
        h.assertionFails customFrontendSeedOnce [
          "programs.t3.desktopSettings.customFrontend must use default mode"
        ]
        && h.throws customFrontendSeedOnce.programs.t3.rawManifest;

      "v2: theme inline css, cssFile, and binary PNG background evaluate without readFile on PNG" =
        h.failingMessages themeAssets == [ ]
        &&
          themeAssets.programs.t3.rawManifest.themes.inline-css.contentHash
          == "sha256:${builtins.hashString "sha256" inlineCssExpected}"
        &&
          fileCssBgSpec.background == {
            extension = "png";
            sourcePath = "${pngBg}";
            contentHash = "sha256:${builtins.hashFile "sha256" pngBg}";
          }
        && !(fileCssBgSpec.background ? sizeBytes)
        && themeAssetsWebp.programs.t3.rawManifest.themes.file-css-bg.background.extension == "webp"
        && themeDepHash themeAssetsWebp != themeDepHash themeAssets;
      "v2: theme rejects css and cssFile together" = h.assertionFails themeBothCss [
        "set only one of css and cssFile"
      ];
      "v2: theme rejects css in both settings JSON and css option" = h.assertionFails themeConflictCss [
        "do not declare CSS both in the theme JSON and separately"
      ];
      "v2: theme rejects unsupported background extension" = h.assertionFails themeBadBg [
        "unsupported background image extension"
      ];

      "v2: defaultTheme, defaultAppearance, and defaultSidebarRowLayout emit stamps and coupling" =
        h.failingMessages serverSeeds == [ ]
        && themeSeedOp.stampPath == [ "defaultThemeSetAt" ]
        && themeSeedOp.coupledGroup == "appearance-theme"
        && themeSeedOp.absorbLegacyUnitPaths == [ [ "defaultThemeSetAt" ] ]
        && appearanceOp.value == "dark"
        && appearanceOp.stampPath == [ "defaultAppearanceSetAt" ]
        && appearanceOp.coupledGroup == "appearance-theme"
        && !(appearanceOp ? absorbLegacyUnitPaths)
        && sidebarOp.stampPath == [ "defaultSidebarRowLayoutSetAt" ]
        && !(sidebarOp ? coupledGroup)
        && h.failingMessages stockSidebarSeed == [ ]
        && (h.findOp stockSidebarSeed.programs.t3.rawManifest [ "defaultSidebarRowLayout" ]).value == { };
      "v2: overlapping stampPath is rejected" =
        h.assertionFails stampOverlap [
          "the timestamp path of server.defaultTheme overlaps another operation, timestamp or migration"
        ]
        && h.throws stampOverlap.programs.t3.rawManifest;

      "v2: clientSettings.migrateDenseDefaults toggles reconcile-dense-defaults migration" =
        h.failingMessages denseDefaultOff == [ ]
        && denseDefaultOff.programs.t3.rawManifest.migrations == [ ]
        && h.failingMessages denseEnforceOnly == [ ]
        && denseEnforceOnly.programs.t3.rawManifest.migrations == [ ];

      "v2: server.serverOwnerDb is passed to both exec and Home Manager activation" =
        h.failingMessages ownerDbCfg == [ ]
        && ownerDbCfg.programs.t3.serverSpec.serverOwnerDb == "/var/lib/t3/owner.db"
        && h.hasAll (lib.concatStringsSep " " ownerDbCfg.programs.t3.serverSpec.command) [
          "--server-owner-db /var/lib/t3/owner.db"
        ]
        && h.hasAll ownerDbCfg.home.activation.iced-t3-reconcile.data [
          "--server-owner-db"
          "/var/lib/t3/owner.db"
        ];

      "v2: lib.withCustomClient evaluates and marks capabilities unknown for custom runtime" =
        customClientRuntime.meta.mainProgram == "t3"
        && customClientRuntime.passthru.unwrapped == stockRuntime
        && builtins.isString customClientRuntime.drvPath
        && customClientHome.programs.t3.rawManifest.capabilities.serverClientSettingsSync == "unknown";
    };

  cliSettings = {
    settings.default.automaticGitFetchInterval = 30000;
    settings.enforce.branchNamePrefix = "t3";
  };
  cliReal = t3With cliSettings;
  recordingReconciler = pkgs.writeShellScriptBin "t3-reconcile" ''
    printf '%s\0' "$@" > "$ICED_T3_TEST_RECORD"
    exit "''${ICED_T3_TEST_EXIT:-0}"
  '';
  cliRecording = t3With (cliSettings // { reconcilerPackage = recordingReconciler; });
  noHelpers = t3With (cliSettings // { helpers.enable = false; });
  packageNames = cfg: map (p: p.name or "") cfg.home.packages;

  cliChecks = {
    "cli: default configuration installs iced-t3 with the flake's t3-reconcile" =
      h.failingMessages cliReal == [ ]
      && builtins.elem "iced-t3" (packageNames cliReal)
      &&
        cliReal.programs.t3.reconcilerPackage
        == self.packages.${pkgs.stdenv.hostPlatform.system}.t3-reconcile;
    "cli: helpers.enable = false installs no iced-t3 command" =
      h.failingMessages noHelpers == [ ]
      && !(lib.any (n: n == "iced-t3" || lib.hasPrefix "iced-t3-" n) (packageNames noHelpers));
  };

  findPackage =
    cfg: name:
    lib.findFirst (p: (p.name or "") == name) (throw "module-tests: missing ${name}") cfg.home.packages;
  toFile = name: value: pkgs.writeText name (builtins.toJSON value);
  scannerFeatures =
    cfg:
    toFile "features.json" (h.normalizeFeatures runtimeLib cfg.programs.t3.effectiveRequiredFeatures);
in
{
  checks =
    minimalChecks
    // lib.optionalAttrs (!(builtins.elem pkgs.stdenv.hostPlatform.system crossSystems)) (
      fullChecks "native" fullNative
    )
    // fullChecks "linux" fullLinux
    // fullChecks "darwin" fullDarwin
    // serviceChecks
    // themeChecks
    // preferenceChecks
    // hiddenOptionChecks
    // forkChecks
    // secretChecks
    // assertionChecks
    // hostOptionChecks
    // moduleMergeChecks
    // v2Checks
    // cliChecks;

  plan = {
    minimal.compiled = minimalT3.compiledManifest;
    full = {
      compiled = fullNative.programs.t3.compiledManifest;
      wrapper = "${fullNative.programs.t3.wrapperPackage}/bin/iced-t3-server";
      diff = "${findPackage fullNative "iced-t3-diff"}/bin/iced-t3-diff";
      adopt = "${findPackage fullNative "iced-t3-adopt"}/bin/iced-t3-adopt";
      cli = "${findPackage fullNative "iced-t3"}/bin/iced-t3";
      reconciler = "${fullNative.programs.t3.reconcilerPackage}/bin/t3-reconcile";
      inherit (fullNative.programs.t3) baseDir stateDir;
    };
    cli =
      let
        fixture = cfg: {
          cli = "${findPackage cfg "iced-t3"}/bin/iced-t3";
          compiled = cfg.programs.t3.compiledManifest;
          reconciler = "${cfg.programs.t3.reconcilerPackage}/bin/t3-reconcile";
          inherit (cfg.programs.t3) stateDir;
        };
      in
      {
        real = fixture cliReal;
        recording = fixture cliRecording;
      };
    ownerDb = {
      cli = "${findPackage ownerDbCfg "iced-t3"}/bin/iced-t3";
      serverOwnerDb = ownerDbCfg.programs.t3.serverSpec.serverOwnerDb;
    };
    scannerFailures = [
      {
        name = "sensitiveProviderInstances";
        features = scannerFeatures sensitive;
      }
      {
        name = "selfTextGeneration";
        features = scannerFeatures selfText;
      }
      {
        name = "hiddenOptionValues";
        features = scannerFeatures hiddenOptions;
      }
    ];
    oracleFailures = [
      {
        name = "fork-only environmentTags";
        manifest = toFile "environment-tags.json" environmentTags.programs.t3.rawManifest;
        expect = [
          "environmentTags"
          "programs.t3.settings.default.environmentTags"
        ];
      }
      {
        name = "fork-only hiddenOptionValues";
        manifest = toFile "hidden-options.json" hiddenOptions.programs.t3.rawManifest;
        expect = [
          "hiddenOptionValues"
          "programs.t3.providers.work.{hiddenModels,hiddenOptionValues,modelOrder}"
        ];
      }
      {
        name = "dead key codexAccountUsageEnabled";
        manifest = toFile "dead-key.json" deadKey.programs.t3.rawManifest;
        expect = [
          "codexAccountUsageEnabled"
          "programs.t3.settings.enforce.codexAccountUsageEnabled"
        ];
      }
      {
        name = "bad driver binaryPath";
        manifest = toFile "bad-driver.json" badDriver.programs.t3.rawManifest;
        expect = [
          "binaryPath"
          "programs.t3.providers.bad"
        ];
      }
    ];
  };
}
