{
  self,
  pkgs,
  system,
  nixpkgs,
  home-manager,
  runtime,
  introspection,
  runtimeLib,
  oracleLib,
  h,
}:
let
  inherit (pkgs) lib;
  nativeLinux = pkgs.stdenv.hostPlatform.isLinux;
  nixosPlatform = if nativeLinux then system else "x86_64-linux";
  policyLib = import ../../modules/shared/policy.nix { inherit runtimeLib oracleLib; };

  baseModule = {
    nixpkgs.hostPlatform = nixosPlatform;
    boot.loader.grub.enable = false;
    fileSystems."/" = {
      device = "none";
      fsType = "tmpfs";
    };
    system.stateVersion = "25.05";
    users.users.alice = {
      isNormalUser = true;
      home = "/home/alice";
    };
    home-manager = {
      useGlobalPkgs = true;
      sharedModules = [ self.homeManagerModules.default ];
      users.alice.home.stateVersion = "25.05";
    };
  };

  mkNixos =
    modules:
    (nixpkgs.lib.nixosSystem {
      modules = [
        self.nixosModules.default
        home-manager.nixosModules.home-manager
        baseModule
      ]
      ++ modules;
    }).config;

  policy = {
    organization = "Iced Test Corp";
    supportUrl = "https://example.com/support";
    settings = {
      automaticGitFetchInterval = 60000;
      "storageCleanup.logsAfterDays" = {
        locked = false;
        value = 14;
      };
    };
    limits = {
      maxRuntimeMode = "auto-accept-edits";
      clients = [ "desktop" ];
      telemetry = false;
    };
  };
  expectedPolicy = {
    schemaVersion = 1;
    inherit (policy) organization supportUrl limits;
    settings = {
      automaticGitFetchInterval = {
        locked = true;
        value = 60000;
      };
      "storageCleanup.logsAfterDays" = {
        locked = false;
        value = 14;
      };
    };
  };

  policyOff = mkNixos [ { services.t3.policy.enable = false; } ];
  policyDirect = mkNixos [
    {
      services.t3.policy = policy // {
        enable = true;
      };
    }
  ];
  policyAlias = mkNixos [
    {
      programs.t3.policy = policy // {
        enable = true;
      };
    }
  ];
  policyFromHome = mkNixos [
    {
      services.t3.policy = {
        enable = true;
        fromHomeManagerUser = "alice";
      };
      home-manager.users.alice.programs.t3 = {
        enable = true;
        policy = policy // {
          enable = true;
        };
      };
    }
  ];
  policyFromHomeWithLocal = mkNixos [
    {
      services.t3.policy = {
        enable = true;
        fromHomeManagerUser = "alice";
        settings.automaticGitFetchInterval = 60000;
      };
      home-manager.users.alice.programs.t3 = {
        enable = true;
        policy = policy // {
          enable = true;
        };
      };
    }
  ];
  standaloneSpecialPath = mkNixos [
    (
      { pkgs, ... }:
      {
        services.t3 = {
          enable = true;
          baseDir = "/var/lib/t3 100%";
          reconcilerPackage = pkgs.writeShellScriptBin "t3-reconcile" "exit 0";
          compiledManifest = pkgs.writeText "iced-t3-manifest.json" "{}";
        };
      }
    )
  ];
  policyFromMissingHome = mkNixos [
    {
      services.t3.policy = {
        enable = true;
        fromHomeManagerUser = "alice";
      };
    }
  ];

  etcPolicy =
    cfg:
    let
      entry = cfg.environment.etc."t3code/policy.json";
    in
    entry.enable
    && entry.mode == "0644"
    && entry.source != null
    && "${entry.source}" == "${cfg.services.t3.policy.policyFile}"
    && cfg.programs.t3.policy.policyFile == cfg.services.t3.policy.policyFile
    && h.noFailures "services.t3" cfg;

  nativePolicy = policyLib.buildPolicyFile (
    policy
    // {
      inherit
        pkgs
        lib
        runtime
        introspection
        ;
    }
  );
  retiredPolicy = policyLib.buildPolicyFile {
    inherit
      pkgs
      lib
      runtime
      introspection
      ;
    settings.linkedEnvironmentsEnabled = true;
  };
  replay = drv: {
    inherit (drv)
      buildCommand
      featureReport
      introspectionFile
      t3Binary
      policySrc
      rootCheck
      ;
  };

  standalone = mkNixos [
    (
      { pkgs, ... }:
      {
        services.t3 = {
          enable = true;
          serviceName = "t3-agent";
          createUser = true;
          reconcilerPackage = pkgs.writeShellScriptBin "t3-reconcile" "exit 0";
          compiledManifest = pkgs.writeText "iced-t3-manifest.json" "{}";
          serverOwnerDb = "/var/lib/t3/owner.db";
          slice = "t3.slice";
          environmentFile = "/run/secrets/t3.env";
          environment.T3_LOG_LEVEL = "info";
        };
      }
    )
  ];
  standaloneService = standalone.systemd.services.t3-agent.serviceConfig;
  secretExtraArgs = mkNixos [
    (
      { pkgs, ... }:
      {
        services.t3 = {
          enable = true;
          reconcilerPackage = pkgs.writeShellScriptBin "t3-reconcile" "exit 0";
          compiledManifest = pkgs.writeText "iced-t3-manifest.json" "{}";
          extraArgs = [
            "--auth-token"
            "secret_arg"
          ];
        };
      }
    )
  ];
  secretPolicySupport = mkNixos [
    {
      services.t3.policy = {
        enable = true;
        supportUrl = "https://user:secret@example.com/support";
      };
    }
  ];

  homeServer =
    server:
    { pkgs, ... }:
    {
      services.t3 = {
        enable = true;
        serviceName = "t3-agent";
        fromHomeManagerUser = "alice";
      };
      home-manager.users.alice.programs.t3 = {
        enable = true;
        reconcilerPackage = pkgs.writeShellScriptBin "t3-reconcile" "exit 0";
        providers.claudeWork = {
          driver = "claudeAgent";
          fork.sensitive = true;
        };
        inherit server;
      };
    };
  inherited = mkNixos [
    (homeServer {
      packageOnly = true;
      port = 4999;
      serverOwnerDb = "/var/lib/t3/inherited-owner.db";
    })
  ];
  inheritedHome = inherited.home-manager.users.alice;
  inheritedT3 = inherited.services.t3;
  competing = mkNixos [
    (homeServer {
      enable = true;
      packageOnly = false;
    })
  ];
in
{
  checks = {
    "nixos: policy is off by default" =
      !(policyOff.environment.etc ? "t3code/policy.json")
      && policyOff.services.t3.policy.policyFile == null
      && policyOff.programs.t3.policy.policyFile == null
      && !(policyOff.systemd.services ? t3);
    "nixos: direct services.t3.policy installs /etc/t3code/policy.json" = etcPolicy policyDirect;
    "nixos: programs.t3.policy alias installs the same policy" =
      etcPolicy policyAlias
      &&
        "${policyAlias.services.t3.policy.policyFile}" == "${policyDirect.services.t3.policy.policyFile}";
    "nixos: fromHomeManagerUser installs the user's policy" =
      etcPolicy policyFromHome
      &&
        "${policyFromHome.services.t3.policy.policyFile}"
        == "${policyFromHome.home-manager.users.alice.programs.t3.policyFile}";
    "nixos: fromHomeManagerUser without a user policy fails" =
      h.assertionFails policyFromMissingHome [ "services.t3.policy.fromHomeManagerUser requires" ]
      && !(policyFromMissingHome.environment.etc ? "t3code/policy.json");
    "nixos: fromHomeManagerUser rejects local policy overrides" =
      h.assertionFails policyFromHomeWithLocal
        [ "do not set local settings, limits, or supportUrl alongside fromHomeManagerUser" ];
    "nixos: tmpfiles quotes whitespace and escapes percent" =
      builtins.elem ''d "/var/lib/t3 100%%" 0700 t3 t3 -'' standaloneSpecialPath.systemd.tmpfiles.rules
      && builtins.elem ''d "/var/lib/t3 100%%/userdata" 0700 t3 t3 -'' standaloneSpecialPath.systemd.tmpfiles.rules;

    "nixos: standalone system unit" =
      standaloneService.User == "t3"
      && standaloneService.Group == "t3"
      && standaloneService.Slice == "t3.slice"
      && standaloneService.UMask == "0077"
      && standaloneService.StandardOutput == "null"
      && standaloneService.StandardError == "journal"
      && standaloneService.EnvironmentFile == "/run/secrets/t3.env"
      && builtins.elem "T3CODE_HOME=/var/lib/t3" standaloneService.Environment
      && builtins.elem "T3_LOG_LEVEL=info" standaloneService.Environment
      && !(builtins.any (lib.hasPrefix "OPENSSL_CONF=") standaloneService.Environment)
      && h.hasAll standaloneService.ExecStart [
        "/bin/t3-reconcile exec --state-dir /var/lib/t3/userdata --manifest ${builtins.storeDir}/"
        "--server-owner-db /var/lib/t3/owner.db"
        " -- ${builtins.storeDir}/"
        "/bin/t3 serve --base-dir /var/lib/t3 --host 127.0.0.1 --port 3773"
      ]
      && standalone.systemd.services.t3-agent.wantedBy == [ "multi-user.target" ]
      && h.noFailures "services.t3" standalone;
    "nixos: standalone tmpfiles and system user" =
      builtins.elem "d /var/lib/t3 0700 t3 t3 -" standalone.systemd.tmpfiles.rules
      && builtins.elem "d /var/lib/t3/userdata 0700 t3 t3 -" standalone.systemd.tmpfiles.rules
      && standalone.users.users.t3.isSystemUser
      && standalone.users.users.t3.group == "t3"
      && standalone.users.users.t3.home == "/var/lib/t3"
      && standalone.users.groups ? t3;
    "nixos: no system user without createUser" = !(inherited.users.users ? t3);

    "nixos: fromHomeManagerUser inherits the packageOnly server" =
      inheritedT3.port == 4999
      && "${inheritedT3.compiledManifest}" == "${inheritedHome.programs.t3.compiledManifest}"
      && "${inheritedT3.reconcilerPackage}" == "${inheritedHome.programs.t3.reconcilerPackage}"
      && inheritedT3.environment.T3CODE_SENSITIVE_PROVIDER_INSTANCES == "claudeWork"
      && h.hasAll inherited.systemd.services.t3-agent.serviceConfig.ExecStart [
        "--port 4999"
        "--server-owner-db /var/lib/t3/inherited-owner.db"
      ]
      && builtins.elem "T3CODE_SENSITIVE_PROVIDER_INSTANCES=claudeWork" inherited.systemd.services.t3-agent.serviceConfig.Environment
      && !(inheritedHome.systemd.user.services ? t3)
      && h.noFailures "services.t3" inherited;
    "nixos: fromHomeManagerUser keeps T3CODE_HOME on the system baseDir" =
      inheritedT3.environment.T3CODE_HOME == inheritedT3.baseDir
      && inheritedT3.baseDir == "/var/lib/t3"
      && inheritedHome.programs.t3.serverSpec.environment.T3CODE_HOME == "/home/alice/.t3"
      && builtins.elem "T3CODE_HOME=/var/lib/t3" inherited.systemd.services.t3-agent.serviceConfig.Environment;
    "nixos: fromHomeManagerUser rejects a live user service" = h.assertionFails competing [
      "services.t3.fromHomeManagerUser cannot share a live user service"
    ];
    "nixos: secret extraArgs rejected at eval" =
      h.throws secretExtraArgs.systemd.services.t3.serviceConfig.ExecStart;
    "nixos: secret policy supportUrl rejected at eval" =
      h.throws secretPolicySupport.services.t3.policy.policyFile;
  };

  plan = {
    policy = {
      expected = expectedPolicy;
      files = [
        nativePolicy
      ]
      ++ lib.optionals nativeLinux [
        policyDirect.services.t3.policy.policyFile
        policyFromHome.services.t3.policy.policyFile
      ];
      retired = replay retiredPolicy;
      accepted = replay nativePolicy;
    };
  };
}
